"""T10 主动发现：不用等用户开口，板子出问题时预览页自己提示一行。

关键约束：
- 只扫最后一个 [boot] 之后的内容（复位恢复正常后，旧日志里的 HardFault 不许再冒出来）；
- 只说看到的现象，不报根因、不提故障编号；
- 同一条线索要冷却，别在预览页一秒钟刷一行。
"""
import pytest

from embedeye import watch
from support import wait_until

BOOT_OK = """[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200
[dbg] oled init ret=0
[dbg] oled fill ret=0
[dbg] led=1 key=1"""

HARDFAULT = """[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200
[dbg] oled init ret=0
[fault] HardFault
[fault] CFSR=0x00008200 HFSR=0x40000000 BFAR=0xFFFFFFF0"""

OVERFLOW = """[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200
[rtos] creating task
[rtos] task overflow: ovf"""

ASSERT = """[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200
[rtos] queue ready, press key
[fatal] assert failed at queue.c:1234"""


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# ---------------------------------------------------------------- 认得出来
def test_hardfault_is_noticed():
    assert "HardFault" in watch.scan(HARDFAULT)


def test_task_overflow_is_noticed():
    assert "task overflow" in watch.scan(OVERFLOW)


def test_assert_failure_is_noticed():
    assert "断言" in watch.scan(ASSERT)


def test_garbled_serial_is_noticed():
    assert "乱码" in watch.scan("\ufffd" * 80)


def test_oled_error_is_noticed():
    text = BOOT_OK.replace("oled fill ret=0", "oled fill ret=3")
    assert "ret=3" in watch.scan(text)


def test_healthy_board_says_nothing():
    assert watch.scan(BOOT_OK) == ""
    assert watch.scan("") == ""
    assert watch.scan(None) == ""


# ---------------------------------------------------------------- 只看最后一段
def test_fault_before_the_last_boot_is_ignored():
    """复位恢复正常之后，旧日志里的 HardFault 不许再冒出来（演示会翻车的那一条）。"""
    assert watch.scan(HARDFAULT + "\n" + BOOT_OK) == ""


def test_fault_after_a_later_boot_is_still_noticed():
    assert watch.scan(BOOT_OK + "\n" + HARDFAULT) != ""


# ---------------------------------------------------------------- 不刷屏
def test_the_same_clue_is_not_repeated():
    clock = FakeClock()
    watcher = watch.Watcher(cooldown=60, clock=clock)
    assert watcher.check(HARDFAULT) != ""
    clock.now += 10
    assert watcher.check(HARDFAULT) == ""
    clock.now += 60
    assert watcher.check(HARDFAULT) != ""


def test_a_different_clue_is_reported_right_away():
    clock = FakeClock()
    watcher = watch.Watcher(cooldown=60, clock=clock)
    assert "HardFault" in watcher.check(HARDFAULT)
    clock.now += 1
    assert "task overflow" in watcher.check(OVERFLOW)


def test_quiet_board_does_not_reset_the_cooldown():
    clock = FakeClock()
    watcher = watch.Watcher(cooldown=60, clock=clock)
    watcher.check(HARDFAULT)
    clock.now += 10
    assert watcher.check(BOOT_OK) == ""
    clock.now += 10
    assert watcher.check(HARDFAULT) == ""


# ---------------------------------------------------------------- 板端
class FakeSerial:
    def __init__(self, text):
        self.text = text

    def snapshot(self):
        return self.text

    def full_snapshot(self):
        return self.text

    def info(self):
        return {"ok": True, "baud": 115200, "switched": False, "error": ""}


def test_preview_watch_flashes_a_notice(app):
    app.cfg["ee_serial"] = True
    app.serial = FakeSerial(HARDFAULT)
    app.watch_at = 0.0

    message = app.watch_serial()

    assert "HardFault" in message
    assert "HardFault" in app.notice


def test_preview_watch_is_quiet_without_serial(app):
    app.serial = None
    assert app.watch_serial() == ""
    assert app.notice == ""


def test_board_that_was_just_reset_is_quiet(app):
    """复位后的新会话正常：主动发现不能再拿旧日志报警。"""
    app.cfg["ee_serial"] = True
    app.serial = FakeSerial(HARDFAULT + "\n" + BOOT_OK)
    app.watch_at = 0.0

    assert app.watch_serial() == ""


def test_no_new_data_does_not_repeat_an_old_fault(app):
    """拔掉串口线之后缓冲里还是旧日志：没有新数据就不该再念一遍。"""
    class StaleSerial(FakeSerial):
        def info(self):
            return {"ok": True, "baud": 115200, "switched": False, "error": "", "bytes": 100}

    app.cfg["ee_serial"] = True
    app.serial = StaleSerial(HARDFAULT)
    app.watcher = watch.Watcher(cooldown=0)     # 冷却关掉：只剩“没有新数据”这一条能拦住
    app.watch_at = 0.0

    assert app.watch_serial() != ""
    app.watch_at = 0.0
    assert app.watch_serial() == ""


# ---------------------------------------------------------------- 主动开口
class FakeSink:
    """替身 aplay：只记写了多少字节、有没有被停。"""

    def __init__(self, volume=80):
        self.volume = volume
        self.written = 0
        self.stopped = False

    def write(self, pcm, rate):
        self.written += len(pcm)

    def playing(self):
        return False

    def close(self):
        pass

    def stop(self):
        self.stopped = True


class SpeakingClient:
    key = "test-key"

    def __init__(self):
        self.spoken = []

    def tts_wav_stream(self, text, *args, **kwargs):
        self.spoken.append(text)
        return iter([b"\x00" * 400])


def test_watch_announces_out_loud(app, monkeypatch):
    """分镜里“它突然提醒你”要出声：只在预览页弹一行字，镜头里看不出它主动。"""
    import embedeye.ee as ee

    monkeypatch.setattr(ee, "AplaySink", FakeSink)
    app.cfg["speak"] = True
    app.cfg["ee_serial"] = True
    app.client = SpeakingClient()
    app.serial = FakeSerial(HARDFAULT)
    app.watch_at = 0.0

    assert app.watch_serial() != ""
    assert wait_until(lambda: app.client.spoken, 3.0), "发现异常后应该开口念一句"
    assert "HardFault" in app.client.spoken[0]
    assert wait_until(lambda: not app.announcing, 3.0)


def test_announce_does_nothing_when_speech_is_off(app):
    app.cfg["speak"] = False
    assert app.announce("串口里出现 HardFault") is False


def test_announce_does_not_talk_over_the_user(app):
    app.cfg["speak"] = True
    app.state = "listen"
    assert app.announce("串口里出现 HardFault") is False
    app.state = "preview"
    app.busy = True
    assert app.announce("串口里出现 HardFault") is False
    app.busy = False
    app.announcing = True
    assert app.announce("串口里出现 HardFault") is False, "同一时间只念一句"


def test_stop_announce_stops_the_speaker(app):
    sink = FakeSink()
    app.sink = sink
    app.announcing = True

    app.stop_announce()

    assert sink.stopped is True
    assert app.announcing is False


def test_pressing_ask_stops_the_announcement_before_recording(app, monkeypatch):
    """提示还在念的时候按“提问”，要先停播放，不然麦克风会把自己的声音录进去。"""
    import embedeye.ee as ee
    order = []

    class FakeListener:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            order.append("listen")

        def stop(self):
            pass

    app.asr.ready = True
    app.state = "preview"
    monkeypatch.setattr(ee, "Listener", FakeListener)
    monkeypatch.setattr(app, "stop_announce", lambda: order.append("stop"))
    monkeypatch.setattr(app, "busy", False, raising=False)

    app.on_main()

    assert order[0] == "stop", "先停播放，再开始录音"
    assert "listen" in order
