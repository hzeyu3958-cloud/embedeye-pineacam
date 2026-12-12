"""T2：串口缓冲、截断、波特率自动切换，以及串口失败时提问照常。"""
import time

import pytest

from embedeye import serial_probe
from support import FakeClient, wait_until, write_jpeg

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
