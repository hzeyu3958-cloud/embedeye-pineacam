"""T9 自动复位：体检发现异常时给目标板一个 NRST 脉冲，等新的 [boot] 再体检一次。

为什么要有：串口缓冲会一直留着旧日志。板子换回正常固件但没复位时，`[boot]` 还是旧的、
HardFault 还在缓冲里，光靠“只看最后一个 [boot]”判断不了“现在好不好”。
"""
import json
import pathlib
import threading
import time
from types import SimpleNamespace

import pytest

from embedeye import board_reset, pipeline
from embedeye.ee import EmbedEyeApp
from pcamp import config as pcamp_config
from support import wait_until, write_jpeg

BOOT_OK = """[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200
[dbg] oled init ret=0
[dbg] oled fill ret=0
[dbg] led=1 key=1
[dbg] led=0 key=1"""

HARDFAULT = """[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200
[dbg] oled init ret=0
[fault] HardFault
[fault] CFSR=0x00008200 HFSR=0x40000000 BFAR=0xFFFFFFF0"""

BAD_REPLY = """【结论】板子有异常：启动日志里出现过 HardFault。
【体检结果】串口：异常，没有收到数据；启动日志：异常，日志里出现 HardFault；指示灯：待看图确认，日志里 led 在翻转；屏幕：待看图确认，oled fill ret=0
【建议】1. 先按一下复位再看一遍串口。
【口播】板子有异常。"""

GOOD_REPLY = """【结论】这块板基本正常。
【体检结果】串口：正常，读到 4 行日志，波特率 115200；启动日志：正常，SYSCLK 72MHz；指示灯：待看图确认，日志里 led 在翻转；屏幕：待看图确认，oled fill ret=0
【建议】1. 按一下按键看日志有没有变化。
【口播】板子基本正常。"""

STILL_BAD_REPLY = """【结论】故障仍然存在：复位之后启动日志里又出现 HardFault。
【体检结果】串口：正常，读到 4 行日志，波特率 115200；启动日志：异常，日志里出现 HardFault；指示灯：待看图确认，日志里 led 在翻转；屏幕：待看图确认，oled fill ret=0
【建议】1. 先查触发条件，别急着重烧。
【口播】故障还在，复位没解决。"""


class FakePinmap:
    def __init__(self):
        self.calls = []

    def set_pin_function(self, pin, func):
        self.calls.append((pin, func))
        return 0


class FakeDevice:
    def __init__(self, name, mode):
        self.name, self.mode = name, mode
        self.values = []

    def value(self, level=None):
        if level is None:
            return self.values[-1] if self.values else 0
        self.values.append(level)
        return level


class FakeGpio:
    Mode = SimpleNamespace(IN="IN", OUT="OUT")

    def __init__(self, fail=False):
        self.devices = []
        self.fail = fail

    def GPIO(self, name, mode):
        if self.fail:
            raise OSError("GPIO 打不开")
        device = FakeDevice(name, mode)
        self.devices.append(device)
        return device


def make_reset(pin="A23", gpio=None, pinmap=None, sleeps=None, fail=False):
    sleeps = sleeps if sleeps is not None else []
    return board_reset.BoardReset(pin, gpio_module=gpio or FakeGpio(fail=fail),
                                  pinmap_module=pinmap or FakePinmap(),
                                  sleep=sleeps.append, settle_s=0)


# ---------------------------------------------------------------- 纯逻辑
def test_no_pin_means_nothing_is_touched():
    sleeps = []
    reset = make_reset(pin="", sleeps=sleeps)
    assert reset.available is False
    assert reset.pulse() is False
    assert sleeps == []


def test_pin_name_is_expanded_to_a_gpio_name():
    assert board_reset.parse_pin("A23") == ("A23", "GPIOA23")
    assert board_reset.parse_pin("A23=GPIOA23") == ("A23", "GPIOA23")
    assert board_reset.parse_pin(["A23", "GPIOA23"]) == ("A23", "GPIOA23")
    assert board_reset.parse_pin(["A23"]) == ("A23", "GPIOA23")
    assert board_reset.parse_pin("") == ("", "")


def test_pulse_is_low_at_idle_and_high_for_reset():
    gpio, pinmap, sleeps = FakeGpio(), FakePinmap(), []
    reset = board_reset.BoardReset("A23", hold_ms=100, settle_s=0.2, gpio_module=gpio,
                                   pinmap_module=pinmap, sleep=sleeps.append)
    assert reset.pulse() is True
    assert pinmap.calls == [("A23", "GPIOA23")]
    device = gpio.devices[0]
    assert device.mode == "OUT"
    # 中间串 NPN：平时低（截止），复位时给高（导通，把 NRST 拉到地），再回低
    assert device.values == [0, 1, 0]
    assert sleeps == [0.1, 0.2]
    assert reset.count == 1


def test_high_level_is_never_the_idle_state():
    """平时给高会让三极管一直导通，目标板被按在复位里（接线文档要求串 NPN）。"""
    assert board_reset.IDLE_LEVEL == 0
    assert board_reset.RESET_LEVEL == 1
    gpio = FakeGpio()
    reset = board_reset.BoardReset("A23", gpio_module=gpio, pinmap_module=FakePinmap(),
                                   sleep=lambda _s: None, settle_s=0)
    reset.pulse()
    values = gpio.devices[0].values
    assert values[0] == board_reset.IDLE_LEVEL
    assert values[-1] == board_reset.IDLE_LEVEL


def test_gpio_error_is_reported_not_raised():
    reset = make_reset(fail=True)
    assert reset.pulse() is False
    assert "复位失败" in reset.error
    assert reset.count == 0


class FakeSerial:
    """替身串口：复位之后才“打印”新的 [boot]。"""

    def __init__(self, text):
        self.text = text

    def snapshot(self):
        return self.text

    def full_snapshot(self):
        return self.text

    def info(self):
        return {"ok": True, "baud": 115200, "switched": False, "error": ""}


def test_wait_boot_needs_a_new_boot_line():
    serial = FakeSerial(HARDFAULT)
    sleeps = []
    reset = board_reset.BoardReset("A23", gpio_module=FakeGpio(), pinmap_module=FakePinmap(),
                                   sleep=sleeps.append, settle_s=0)
    assert reset.wait_boot(serial.snapshot, before=serial.text, timeout=0.3) is False
    serial.text = HARDFAULT + "\n" + BOOT_OK
    assert reset.wait_boot(serial.snapshot, before=HARDFAULT, timeout=0.3) is True


def test_wait_boot_gives_up_when_the_job_is_cancelled():
    sleeps = []
    reset = board_reset.BoardReset("A23", gpio_module=FakeGpio(), pinmap_module=FakePinmap(),
                                   sleep=sleeps.append, settle_s=0)
    assert reset.wait_boot(lambda: "", before="", timeout=5, should_continue=lambda: False) is False
    assert sleeps == []


def test_has_problem_only_counts_real_faults():
    assert pipeline.has_problem(pipeline.checkup(BOOT_OK, {})) is False
    assert pipeline.has_problem(pipeline.checkup(HARDFAULT, {})) is True
    assert pipeline.has_problem(None) is False


# ---------------------------------------------------------------- 板端接线
class SequencedClient:
    """按顺序吐答案的假模型：第一次体检给异常，复位后给正常。"""

    key = "test-key"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0
        self.images = []
        self.prompts = []

    def complete(self, model, messages, max_tokens=600, images=None):
        index = min(self.calls, len(self.replies) - 1)
        self.calls += 1
        self.images.append(images[0] if images else None)
        self.prompts.append(messages[-1]["content"])
        return self.replies[index]

    def tts_wav_stream(self, *args, **kwargs):
        return iter(())


class FakeReset:
    """替身复位：pulse 时往串口里补一段正常启动日志。"""

    def __init__(self, serial, boot=BOOT_OK, works=True):
        self.serial, self.boot, self.works = serial, boot, works
        self.available = True
        self.count = 0
        self.error = ""
        self.pulses = 0

    def pulse(self):
        self.pulses += 1
        if not self.works:
            self.error = "复位失败：GPIO 打不开"
            return False
        self.count += 1
        self.serial.text = self.serial.text + "\n" + self.boot
        return True

    def wait_boot(self, snapshot, before="", timeout=0, interval=0, should_continue=None):
        return board_reset.boot_count(snapshot()) > board_reset.boot_count(before)


LATE_FAULT = "[fault] HardFault\n[fault] CFSR=0x00008200 HFSR=0x40000000 BFAR=0xFFFFFFF0"


class LateFaultReset(FakeReset):
    """复位后先正常打印，过一会儿才 HardFault——F06 真实的样子（约 3 秒）。"""

    def __init__(self, serial, fault_after=1.0):
        super().__init__(serial)
        self.fault_after = fault_after
        self.timers = []

    def pulse(self):
        ok = super().pulse()
        timer = threading.Timer(self.fault_after, self._fault)
        timer.daemon = True
        timer.start()
        self.timers.append(timer)
        return ok

    def _fault(self):
        self.serial.text = self.serial.text + "\n" + LATE_FAULT


@pytest.fixture
def board_app(app, tmp_path):
    app.cfg["ee_serial"] = True
    app.auto_image = str(write_jpeg(tmp_path / "board.jpg"))
    app.cfg["speak"] = False
    app.cfg["ee_reset_recheck_s"] = 0          # 只有专门测等待的用例才调大
    app.JOIN_TIMEOUT = 0.2
    return app


def _ask_checkup(app):
    app.begin_question("帮我检查一下这块板")
    assert wait_until(lambda: not app.busy and app.answer is not None, 5.0)


def _newest_meta(data_dir):
    records_dir = pathlib.Path(data_dir) / "records"
    newest = max(records_dir.iterdir(), key=lambda p: p.stat().st_mtime)
    return json.loads((newest / "meta.json").read_text(encoding="utf-8"))


def test_checkup_resets_the_board_and_rechecks(board_app):
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = FakeReset(serial)
    board_app.client = SequencedClient([BAD_REPLY, GOOD_REPLY])

    _ask_checkup(board_app)

    assert board_app.reset.pulses == 1, "体检异常时应该复位一次"
    assert board_app.client.calls == 2, "复位之后要重新体检一次"
    assert board_app.last_result.reset is True
    texts = [text for text, _color, _scale in board_app.result_items()]
    assert any("已自动复位" in text for text in texts)


def test_healthy_board_is_not_reset(board_app):
    serial = FakeSerial(BOOT_OK)
    board_app.serial = serial
    board_app.reset = FakeReset(serial)
    board_app.client = SequencedClient([GOOD_REPLY])

    _ask_checkup(board_app)

    assert board_app.reset.pulses == 0
    assert board_app.client.calls == 1
    texts = [text for text, _color, _scale in board_app.result_items()]
    assert not any("已自动复位" in text for text in texts)


def test_reset_that_fails_still_returns_the_first_report(board_app):
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = FakeReset(serial, works=False)
    board_app.client = SequencedClient([BAD_REPLY, GOOD_REPLY])

    _ask_checkup(board_app)

    assert board_app.reset.pulses == 1
    assert board_app.client.calls == 1, "复位失败就别再问模型一次"
    assert board_app.last_result.reset is False
    assert "HardFault" in board_app.last_result.checkup.state("启动日志") or \
        board_app.last_result.checkup.state("启动日志") == "异常"


def test_reset_needs_a_configured_pin(board_app):
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = board_reset.BoardReset("")
    board_app.client = SequencedClient([BAD_REPLY])

    _ask_checkup(board_app)

    assert board_app.client.calls == 1
    assert board_app.last_result.reset is False


def test_recheck_waits_for_the_board_to_settle(board_app):
    """F06 复位后要 3 秒才进 HardFault：刚看到 [boot] 就复查，会把坏的报成好的。"""
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = LateFaultReset(serial, fault_after=0.15)
    board_app.cfg["ee_reset_recheck_s"] = 0.5
    board_app.client = SequencedClient([BAD_REPLY, BAD_REPLY])

    started = time.monotonic()
    _ask_checkup(board_app)
    spent = time.monotonic() - started

    assert spent >= 0.5, "见到 [boot] 之后要等够时间"
    assert board_app.last_result.checkup.state("启动日志") == "异常", \
        "等出来的 HardFault 不能丢（否则坏的报成好的）"


def test_without_the_wait_a_late_fault_looks_healthy(board_app):
    """反证：松开复位就复查，F06 的 HardFault 还没出现，会被报成“正常”。"""
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = LateFaultReset(serial, fault_after=0.3)
    board_app.cfg["ee_reset_recheck_s"] = 0
    board_app.client = SequencedClient([BAD_REPLY, GOOD_REPLY])

    _ask_checkup(board_app)

    assert board_app.last_result.checkup.state("启动日志") == "正常", \
        "这条能过就说明等待真的在起作用（不然 bad->good 的老问题又会回来）"


def test_the_wait_defaults_to_five_seconds(board_app):
    assert EmbedEyeApp.RECHECK_DELAY_S == 5.0
    assert pcamp_config.DEFAULTS["ee_reset_recheck_s"] == 5.0
    board_app.cfg.pop("ee_reset_recheck_s", None)
    assert board_app._recheck_delay() == 5.0
    board_app.cfg["ee_reset_recheck_s"] = "坏值"
    assert board_app._recheck_delay() == 5.0, "配置写错就退回默认值，别崩"


def test_recheck_takes_a_new_photo(board_app, monkeypatch):
    """灯和屏幕看的是画面：复查必须重新拍，不能拿复位前的照片充数。"""
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = FakeReset(serial)
    board_app.client = SequencedClient([BAD_REPLY, GOOD_REPLY])
    monkeypatch.setattr(board_app, "repicture", lambda: b"fresh-photo")

    _ask_checkup(board_app)

    assert board_app.client.images[0] != b"fresh-photo"
    assert board_app.client.images[1] == b"fresh-photo"
    assert board_app.last_result.sent_jpeg == b"fresh-photo"


def test_without_a_new_photo_the_old_one_is_not_reused(board_app, monkeypatch):
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = FakeReset(serial)
    board_app.client = SequencedClient([BAD_REPLY, GOOD_REPLY])
    monkeypatch.setattr(board_app, "repicture", lambda: None)

    _ask_checkup(board_app)

    assert board_app.client.images[1] is None, "拍不到新照片就别拿旧画面判灯和屏幕"
    assert "照片" in board_app.notice


def test_both_reports_are_kept(board_app):
    """复位会抹掉现场：F08 这种按键才触发的故障，第一次查到的异常不能被覆盖。"""
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = FakeReset(serial)
    board_app.client = SequencedClient([BAD_REPLY, GOOD_REPLY])

    _ask_checkup(board_app)

    previous = board_app.last_result.previous
    assert previous is not None and previous.checkup is not None
    assert pipeline.has_problem(previous.checkup) is True
    assert previous is not board_app.last_result

    texts = [text for text, _color, _scale in board_app.result_items()]
    assert "复位前（报了问题的那次）" in texts
    assert "复位后（现在）" in texts
    assert any("启动日志：异常" in text for text in texts)

    meta = _newest_meta(board_app.data_dir)
    assert meta["checkup_reset"] is True
    assert any(row["state"] == "异常" for row in meta["checkup_before"])
    assert any(row["state"] == "异常" for row in meta["checkup_after"]) is False


# ---------------------------------------------------------------- 复查拍照
class FakeImage:
    def copy(self):
        return FakeImage()

    def to_jpeg(self, quality=90):
        return SimpleNamespace(to_bytes=lambda: b"slow-photo")


class SlowCamera:
    """真实相机：open() 之后过一会儿才出第一帧。"""

    def __init__(self, delay=0.1):
        self.opened = time.monotonic()
        self.delay = delay
        self.reads = 0
        self.closed = False

    def read(self, block=False):
        self.reads += 1
        if time.monotonic() - self.opened < self.delay:
            return None
        return FakeImage()

    def close(self):
        self.closed = True


def _use_camera(board_app, monkeypatch, cam, settle):
    import embedeye.ee as ee
    board_app.auto_image = ""                     # 走摄像头，不用测试图
    board_app.cfg["ae_settle_s"] = settle
    monkeypatch.setattr(ee.camera, "Camera", lambda w, h: cam)


def test_repicture_waits_for_the_first_frame(board_app, monkeypatch):
    """刚打开摄像头就非阻塞读一帧，真实相机这时还没出图，会拿到空。"""
    cam = SlowCamera(delay=0.1)
    _use_camera(board_app, monkeypatch, cam, settle=0.05)

    jpeg = board_app.repicture()

    assert jpeg == b"slow-photo"
    assert cam.reads > 1, "读一次不够，要循环等到有帧"
    assert cam.closed


def test_repicture_waits_for_the_exposure_to_settle(board_app, monkeypatch):
    """前 1.2 秒曝光没收敛（发白），等满 ae_settle_s 再拍。"""
    cam = SlowCamera(delay=0.0)
    _use_camera(board_app, monkeypatch, cam, settle=0.3)

    started = time.monotonic()
    assert board_app.repicture() == b"slow-photo"
    spent = time.monotonic() - started

    assert spent >= 0.3, "等曝光稳定"
    assert cam.reads > 1


def test_repicture_gives_up_when_the_camera_never_delivers(board_app, monkeypatch):
    cam = SlowCamera(delay=99)
    _use_camera(board_app, monkeypatch, cam, settle=0)
    board_app.PHOTO_WAIT_S = 0.3

    assert board_app.repicture() is None


# ---------------------------------------------------------------- 结论不能“洗白”
def test_the_model_is_told_what_was_wrong_before_the_reset(board_app):
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = FakeReset(serial)
    board_app.client = SequencedClient([BAD_REPLY, GOOD_REPLY])

    _ask_checkup(board_app)

    prompt = board_app.client.prompts[1]
    assert "【复位前】" in prompt
    assert "HardFault" in prompt
    assert "暂时正常" in prompt


def test_after_reset_it_says_temporarily_normal(board_app):
    """F08 按键才触发：复位后自然看不到，不能因此说“没问题”。"""
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = FakeReset(serial)
    board_app.client = SequencedClient([BAD_REPLY, GOOD_REPLY])

    _ask_checkup(board_app)

    answer = board_app.last_result.answer
    assert answer.conclusion.startswith("暂时正常")
    assert "HardFault" in answer.conclusion
    assert "复位前" in answer.oral, "语音也不能说“没问题”"
    assert "暂时正常" in answer.oral


def test_a_model_that_already_says_it_is_not_duplicated(board_app):
    reply = (GOOD_REPLY
             .replace("【结论】这块板基本正常。", "【结论】暂时正常，复位前启动日志里出现过 HardFault。")
             .replace("【口播】板子基本正常。", "【口播】现在暂时正常，复位前出过 HardFault。"))
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = FakeReset(serial)
    board_app.client = SequencedClient([BAD_REPLY, reply])

    _ask_checkup(board_app)

    answer = board_app.last_result.answer
    assert answer.conclusion.count("复位前") == 1
    assert answer.oral.count("暂时") == 1


def test_fault_that_survives_the_reset_is_not_called_temporary_normal(board_app):
    """复位没解决问题：结论和口播都必须说“故障仍然存在”，不能说“暂时正常”。"""
    serial = FakeSerial(HARDFAULT)
    board_app.serial = serial
    board_app.reset = FakeReset(serial, boot=HARDFAULT)      # 复位之后又 HardFault
    board_app.client = SequencedClient([BAD_REPLY, STILL_BAD_REPLY])

    _ask_checkup(board_app)

    result = board_app.last_result
    assert pipeline.has_problem(result.checkup) is True, "复位后还是坏的，不能被洗白"

    answer = result.answer
    assert "暂时正常" not in answer.conclusion
    assert "暂时正常" not in answer.oral
    assert "故障仍然存在" in answer.conclusion

    prompt = board_app.client.prompts[1]
    assert "故障仍然存在" in prompt
    assert "暂时正常，复位前出现过" not in prompt, "这种情况不该让模型写“暂时正常”"


# ---------------------------------------------------------------- 出错也要松开复位脚
def _flaky_reset(make_device):
    class Gpio(FakeGpio):
        def GPIO(self, name, mode):
            device = make_device(name, mode)
            self.devices.append(device)
            return device

    gpio = Gpio()
    reset = board_reset.BoardReset("A23", gpio_module=gpio, pinmap_module=FakePinmap(),
                                   sleep=lambda _s: None, settle_s=0)
    return gpio, reset


def test_pulse_failure_still_returns_pin_to_idle():
    """给高那一步出错也必须回低：停在高位等于把目标板一直按在复位里。"""
    class StuckHigh(FakeDevice):
        def value(self, level=None):
            if level == board_reset.RESET_LEVEL:
                raise OSError("驱动报错")
            return FakeDevice.value(self, level)

    gpio, reset = _flaky_reset(StuckHigh)
    assert reset.pulse() is False
    assert "复位失败" in reset.error
    assert reset.count == 0
    assert gpio.devices[0].values[-1] == board_reset.IDLE_LEVEL


def test_pulse_retries_returning_to_idle():
    """回低那一步偶发出错：再写一次，引脚不能停在高位。脉冲已经给过，回低成功就算成功。"""
    class FailFirstLow(FakeDevice):
        failed = False

        def value(self, level=None):
            if level == board_reset.IDLE_LEVEL and self.values and not self.failed:
                self.failed = True
                raise OSError("第一次回低失败")
            return FakeDevice.value(self, level)

    gpio, reset = _flaky_reset(FailFirstLow)
    assert reset.pulse() is True
    assert reset.error == "" and reset.count == 1
    assert gpio.devices[0].values == [board_reset.IDLE_LEVEL, board_reset.RESET_LEVEL,
                                      board_reset.IDLE_LEVEL]


def test_release_puts_pin_back_to_idle_only_if_it_was_used():
    """退出应用时放回低电平；从没复位过就一个引脚都不碰。"""
    gpio = FakeGpio()
    reset = board_reset.BoardReset("A23", gpio_module=gpio, pinmap_module=FakePinmap(),
                                   sleep=lambda _s: None, settle_s=0)
    reset.release()
    assert gpio.devices == []
    assert reset.pulse() is True
    reset.release()
    reset.release()                                   # 重复调用没有副作用
    assert gpio.devices[0].values == [0, 1, 0, 0]
