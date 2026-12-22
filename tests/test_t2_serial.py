"""T2：串口缓冲、截断、波特率自动切换，以及串口失败时提问照常。"""
import importlib.util
import os
import time

import pytest

from embedeye import serial_probe
from support import FakeClient, wait_until, write_jpeg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CLEAN = b"[boot] UART1 115200 ready\r\n[dbg] RCC->APB2ENR=0x00000004\r\n[dbg] HAL_Init ok\r\n"
GARBAGE = bytes(range(0x80, 0xff)) * 20          # 波特率不对时读到的样子


class FakePort:
    def __init__(self, payload=b"", chunk=64, broken=False):
        self.payload = payload
        self.chunk = chunk
        self.broken = broken
        self.closed = False

    def read(self):
        if self.broken:
            raise OSError("ttyS4 已断开")
        data, self.payload = self.payload[:self.chunk], self.payload[self.chunk:]
        return data

    def close(self):
        self.closed = True


def make_probe(ports, **kwargs):
    opened = []

    def opener(device, baud):
        opened.append(baud)
        return ports.get(baud, FakePort())

    kwargs.setdefault("window_s", 0.3)
    kwargs.setdefault("min_bytes", 16)
    kwargs.setdefault("read_interval", 0.01)
    probe = serial_probe.SerialProbe(opener=opener, **kwargs)
    return probe, opened


def test_buffer_keeps_last_lines():
    probe, _ = make_probe({115200: FakePort(CLEAN)}, keep_lines=2)
    probe.start()
    assert wait_until(lambda: probe.snapshot(), 2.0)
    time.sleep(0.05)
    lines = probe.snapshot().splitlines()
    assert len(lines) <= 2
    assert "HAL_Init ok" in probe.snapshot()
    probe.stop()


def test_snapshot_is_truncated():
    big = ("x" * 99 + "\n").encode() * 200
    probe, _ = make_probe({115200: FakePort(big)}, keep_chars=300, keep_lines=500)
    probe.start()
    assert wait_until(lambda: len(probe.snapshot()) == 300, 2.0)
    assert len(probe.snapshot()) == 300
    assert probe.info()["ok"] is True
    probe.stop()


def test_full_snapshot_keeps_the_start_of_the_last_boot():
    """板子跑久了启动日志会被挤出缓冲：体检要的那一段得另存着。"""
    payload = CLEAN + b"[dbg] led=1 key=1\r\n" * 400
    probe, _ = make_probe({115200: FakePort(payload)}, keep_chars=300)
    probe.start()
    assert wait_until(lambda: probe.info()["bytes"] >= len(payload), 5.0)
    assert "[boot]" not in probe.snapshot()
    full = probe.full_snapshot()
    assert "[boot]" in full
    assert "HAL_Init ok" in full
    probe.stop()


def test_info_reports_how_long_the_port_has_been_silent():
    """收到过一次数据之后 ok 一直是 True，所以还得报出“多久没有新数据”。"""
    probe, _ = make_probe({115200: FakePort(CLEAN)})
    probe.start()
    assert wait_until(lambda: probe.info()["bytes"] >= len(CLEAN), 2.0)
    assert probe.info()["idle_s"] < 1.0
    time.sleep(0.4)
    assert probe.info()["idle_s"] >= 0.3
    probe.stop()


def test_baud_switch_when_garbage():
    probe, opened = make_probe({115200: FakePort(GARBAGE), 9600: FakePort(CLEAN)})
    probe.start()
    assert wait_until(lambda: probe.info()["baud"] == 9600, 3.0)
    assert wait_until(lambda: "HAL_Init ok" in probe.snapshot(), 2.0)
    info = probe.info()
    assert info["switched"] is True
    assert info["baud"] == 9600
    assert opened[0] == 115200 and 9600 in opened
    probe.stop()


def test_no_switch_when_clean():
    probe, opened = make_probe({115200: FakePort(CLEAN)})
    probe.start()
    assert wait_until(lambda: probe.info()["ok"], 2.0)
    assert probe.info()["baud"] == 115200
    assert probe.info()["switched"] is False
    assert opened == [115200]
    probe.stop()


def test_silent_port_keeps_configured_baud():
    probe, _ = make_probe({})
    probe.start()
    time.sleep(0.5)
    info = probe.info()
    assert info["ok"] is False
    assert info["baud"] == 115200
    assert probe.snapshot() == ""
    probe.stop()


def test_open_failure_is_recorded_not_raised():
    def opener(device, baud):
        raise OSError("没有这个设备")

    probe = serial_probe.SerialProbe(opener=opener, window_s=0.05, min_bytes=8)
    probe.start()
    assert wait_until(lambda: probe.info()["error"], 2.0)
    assert probe.info()["ok"] is False
    assert probe.snapshot() == ""
    probe.stop()


def test_disconnect_keeps_what_was_read():
    ports = {115200: FakePort(CLEAN[:40], broken=False)}
    probe, _ = make_probe(ports)
    probe.start()
    assert wait_until(lambda: probe.info()["ok"], 2.0)
    ports[115200].broken = True
    assert wait_until(lambda: "断开" in probe.info()["error"], 2.0)
    assert probe.snapshot()
    probe.stop()


def test_text_quality():
    assert serial_probe.text_quality(CLEAN) == 1.0
    assert serial_probe.text_quality(GARBAGE) < 0.5
    assert serial_probe.text_quality("中文也能算可打印\r\n".encode()) == 1.0
    assert serial_probe.text_quality(b"") == 0.0


# ---------------------------------------------------------------- 运行中重新判定
class DelayedPort(FakePort):
    """开机时还没打印，过一会儿才开始往外发。"""

    def __init__(self, payload=b"", chunk=64, delay_s=0.0):
        super().__init__(payload, chunk)
        self.ready_at = time.monotonic() + delay_s

    def read(self):
        if time.monotonic() < self.ready_at:
            return b""
        return super().read()


def test_garbage_after_a_silent_start_finds_the_right_baud():
    """开机时目标板没打印，之后按 9600 发：要重新判定，不能一直收乱码。"""
    ports = {115200: DelayedPort(GARBAGE, delay_s=0.5), 9600: FakePort(CLEAN)}
    probe, _opened = make_probe(ports, reselect_gap_s=0.0)
    probe.start()
    assert wait_until(lambda: probe.info()["baud"] == 9600, 6.0), probe.info()
    assert wait_until(lambda: "HAL_Init ok" in probe.snapshot(), 2.0)
    assert probe.info()["switched"] is True
    probe.stop()


def test_garbage_without_a_better_rate_keeps_the_same_baud():
    """都读不出文字时不要来回换速率，记一条错误继续听。"""
    ports = {rate: FakePort(GARBAGE) for rate in serial_probe.BAUD_LADDER}
    probe, _opened = make_probe(ports, reselect_gap_s=0.0)
    probe.start()
    assert wait_until(lambda: probe.info()["ok"], 3.0)
    time.sleep(0.6)
    assert probe.info()["baud"] == 115200
    assert "波特率" in probe.info()["error"]
    probe.stop()


def test_auto_baud_off_never_switches():
    """评测采集要关掉自动切换：F01 的乱码必须原样留下来。"""
    ports = {115200: FakePort(GARBAGE), 9600: FakePort(CLEAN)}
    probe, opened = make_probe(ports, auto_baud=False, reselect_gap_s=0.0)
    probe.start()
    assert wait_until(lambda: probe.info()["ok"], 2.0)
    time.sleep(0.5)
    assert probe.info()["baud"] == 115200
    assert probe.info()["switched"] is False
    assert set(opened) == {115200}, opened       # 一个别的速率都没试过
    probe.stop()


def test_app_passes_the_config_switch_to_the_probe(app, monkeypatch):
    """配置里关掉自动切换，应用真的把开关传下去了。"""
    seen = {}

    class Probe:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def start(self):
            return self

    monkeypatch.setattr(serial_probe, "SerialProbe", Probe)
    app.cfg["ee_serial"] = True                  # fixture 默认关掉串口，这里单独打开
    app.cfg["ee_serial_auto_baud"] = False
    assert app._start_serial() is not None
    assert seen["auto_baud"] is False
    app.cfg["ee_serial_auto_baud"] = True
    app._start_serial()
    assert seen["auto_baud"] is True


# ---------------------------------------------------------------- 用例采集
def _load_capture():
    path = os.path.join(ROOT, "tools", "capture_serial.py")
    spec = importlib.util.spec_from_file_location("ee_capture", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_capture_keeps_the_garbage_bytes():
    """F01 的价值就在乱码：抓取工具不许把字节洗干净。"""
    cap = _load_capture()
    data = cap.capture(FakePort(GARBAGE), 0.6, interval=0.01)
    assert data.startswith(GARBAGE[:64])
    text = cap.as_text(data)
    assert "\ufffd" in text
    assert "UART" not in text


def test_capture_reads_for_the_whole_window():
    cap = _load_capture()
    data = cap.capture(FakePort(CLEAN), 0.5, interval=0.01)
    assert b"HAL_Init ok" in data



def test_app_asks_with_serial(app, tmp_path):
    ports = {115200: FakePort(CLEAN)}
    probe, _ = make_probe(ports)
    probe.start()
    assert wait_until(lambda: probe.info()["ok"], 2.0)

    app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    app.client = FakeClient()
    app.serial = probe
    app.begin_question("串口报了什么错")
    assert wait_until(lambda: not app.busy and app.answer is not None, 3.0)
    assert "【串口】" in app.last_result.messages[-1]["content"]
    assert "HAL_Init ok" in app.last_result.messages[-1]["content"]
    probe.stop()


def test_app_asks_when_serial_broken(app, tmp_path):
    """串口打不开时照常提问，只是没有串口段。"""
    def opener(device, baud):
        raise OSError("no such device")

    probe = serial_probe.SerialProbe(opener=opener, window_s=0.05, min_bytes=8)
    probe.start()
    assert wait_until(lambda: probe.info()["error"], 2.0)

    app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    app.client = FakeClient()
    app.serial = probe
    app.begin_question("这个报错是什么意思")
    assert wait_until(lambda: not app.busy and app.answer is not None, 3.0)
    assert app.error == ""
    assert "【串口】" not in app.last_result.messages[-1]["content"]
    assert app.serial_hint(), "界面要提示未读到串口"
    probe.stop()
