"""T9 自动复位：体检发现异常时给目标板一个 NRST 脉冲，等新的 [boot] 再体检一次。

为什么要有：串口缓冲会一直留着旧日志。板子换回正常固件但没复位时，`[boot]` 还是旧的、
HardFault 还在缓冲里，光靠“只看最后一个 [boot]”判断不了“现在好不好”。
"""
from types import SimpleNamespace

import pytest

from embedeye import board_reset, pipeline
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


def test_pulse_pulls_low_then_releases():
    gpio, pinmap, sleeps = FakeGpio(), FakePinmap(), []
    reset = board_reset.BoardReset("A23", hold_ms=100, settle_s=0.2, gpio_module=gpio,
                                   pinmap_module=pinmap, sleep=sleeps.append)
    assert reset.pulse() is True
    assert pinmap.calls == [("A23", "GPIOA23")]
    device = gpio.devices[0]
    assert device.mode == "OUT"
    assert device.values == [1, 0, 1]          # 平时高、拉低复位、松开
    assert sleeps == [0.1, 0.2]
    assert reset.count == 1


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

    def complete(self, model, messages, max_tokens=600, images=None):
        index = min(self.calls, len(self.replies) - 1)
        self.calls += 1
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


@pytest.fixture
def board_app(app, tmp_path):
    app.cfg["ee_serial"] = True
    app.auto_image = str(write_jpeg(tmp_path / "board.jpg"))
    app.cfg["speak"] = False
    app.JOIN_TIMEOUT = 0.2
    return app


def _ask_checkup(app):
    app.begin_question("帮我检查一下这块板")
    assert wait_until(lambda: not app.busy and app.answer is not None, 3.0)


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
