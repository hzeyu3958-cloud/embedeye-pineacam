"""探针采集层：假设备、采集会话的互斥/预算/取消、真机 SPI 适配、校准核验。

真机部分只走 maix 桩：这里能证明「引脚配了、模式对了、每块一次 write_read、返回长度被核对」，
不能证明板子上的时序——那属于上板待核对项。
"""
import json
import os
import threading
import time

import pytest

from embedeye import probe, probe_hw
from probe_support import blocks, hardware_calibration, synth


class FakeClock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def step(self, seconds):
        self.value += seconds


def make_session(device, **kwargs):
    kwargs.setdefault("block_bytes", 4096)
    kwargs.setdefault("max_blocks", 3)
    kwargs.setdefault("budget_s", 5.0)
    return probe_hw.CaptureSession(device, **kwargs)


# ---------------------------------------------------------------- 采集
def test_capture_reads_equal_length_blocks():
    source = blocks(baud=9600)
    device = probe_hw.FakeDevice(blocks=source)
    result = make_session(device).run()
    assert result["status"] == "ok"
    assert device.calls == [4096, 4096, 4096]       # 每块一次、等长全双工
    assert [b["index"] for b in result["blocks"]] == [1, 2, 3]
    assert [b["raw"] for b in result["blocks"]] == [b["raw"] for b in source]
    assert all(b["error"] == "" for b in result["blocks"])
    assert device.closed is True


def test_capture_marks_short_read_as_error():
    device = probe_hw.FakeDevice(blocks=blocks(baud=9600), short_at=1, short_bytes=100)
    result = make_session(device).run()
    assert result["status"] == "error"
    assert result["reason"] == "short_read"
    assert result["blocks"][-1]["got_len"] == 100
    assert result["blocks"][-1]["error"] == "short_read"


def test_capture_stops_after_device_error_and_releases():
    device = probe_hw.FakeDevice(blocks=blocks(baud=9600), fail_at=0)
    result = make_session(device).run()
    assert result["status"] == "error"
    assert result["reason"] == "device_error"
    assert device.closed is True
    assert probe_hw._SESSION_LOCK.locked() is False


def test_capture_respects_budget():
    clock = FakeClock()
    device = probe_hw.FakeDevice(blocks=blocks(baud=9600), on_call=lambda index: clock.step(0.03))
    result = make_session(device, budget_s=0.02, clock=clock).run()
    assert result["status"] == "timeout"
    assert len(result["blocks"]) == 1


def test_capture_cancel_between_blocks():
    cancel = threading.Event()
    device = probe_hw.FakeDevice(blocks=blocks(baud=9600),
                                 on_call=lambda index: cancel.set() if index == 0 else None)
    result = make_session(device, cancel=cancel).run()
    assert result["status"] == "cancelled"
    assert len(result["blocks"]) == 1
    assert device.closed is True


def test_session_is_mutually_exclusive():
    started, release = threading.Event(), threading.Event()

    def on_call(index):
        started.set()
        release.wait(3.0)

    device = probe_hw.FakeDevice(blocks=blocks(baud=9600), on_call=on_call)
    session = make_session(device)
    worker = threading.Thread(target=session.run)
    worker.start()
    try:
        assert started.wait(2.0)
        second = make_session(probe_hw.FakeDevice(blocks=blocks(baud=9600))).run()
        assert second["status"] == "error"
        assert second["reason"] == "busy"
    finally:
        release.set()
        worker.join(3.0)
    assert probe_hw._SESSION_LOCK.locked() is False


# ---------------------------------------------------------------- 真机适配
def test_real_spi_sets_pins_and_checks_length():
    from maix import pinmap, spi

    pinmap.CALLS.clear()
    pinmap.FAIL.clear()
    device = probe_hw.RealSpi(block_bytes=512)
    device.open()
    assert ("B18", "SPI2_MOSI") in pinmap.CALLS
    assert ("B19", "SPI2_MISO") in pinmap.CALLS
    assert ("B20", "SPI2_SCK") in pinmap.CALLS
    assert ("B21", "SPI2_CS1") in pinmap.CALLS
    assert device.dev.spi_id == 2
    assert device.dev.mode == spi.Mode.MASTER
    assert (device.dev.polarity, device.dev.phase, device.dev.bits) == (0, 0, 8)
    assert device.dev.freq == probe_hw.SPI_FREQ_HZ
    assert device.write_read(device.tx, len(device.tx)) == b"\xff" * 512
    device.close()
    assert device.dev is None


def test_real_spi_reports_pinmap_failure():
    from maix import pinmap

    pinmap.FAIL["B20"] = 1
    try:
        with pytest.raises(probe_hw.ProbeError) as info:
            probe_hw.RealSpi(block_bytes=64).open()
        assert info.value.reason == "pinmap"
    finally:
        pinmap.FAIL.clear()


# ---------------------------------------------------------------- 校准
def test_calibration_round_trip(tmp_path):
    path, calibration = hardware_calibration(tmp_path)
    loaded = probe_hw.load_calibration(path)
    assert loaded["measured_hz"] == calibration["measured_hz"]
    probe_hw.verify_calibration(loaded, board="maixcam2", software="test-build")


def test_missing_calibration_file():
    with pytest.raises(probe_hw.ProbeError) as info:
        probe_hw.load_calibration("")
    assert info.value.reason == "calibration_missing"


def test_broken_calibration_file(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(probe_hw.ProbeError) as info:
        probe_hw.load_calibration(str(path))
    assert info.value.reason == "calibration_invalid"


def test_synthetic_calibration_cannot_be_used_on_hardware():
    calibration = synth.calibration(source="synthetic")
    with pytest.raises(probe_hw.ProbeError) as info:
        probe_hw.verify_calibration(calibration)
    assert info.value.reason == "calibration_synthetic"


def test_unverified_calibration_rejected():
    calibration = synth.calibration(source="hardware")
    calibration["verified"] = False
    with pytest.raises(probe_hw.ProbeError) as info:
        probe_hw.verify_calibration(calibration)
    assert info.value.reason == "calibration_unverified"


def test_calibration_board_mismatch():
    calibration = synth.calibration(source="hardware")
    with pytest.raises(probe_hw.ProbeError) as info:
        probe_hw.verify_calibration(calibration, board="other-board")
    assert info.value.reason == "calibration_board"


def test_save_calibration_is_json(tmp_path):
    path = os.path.join(str(tmp_path), "nested", "cal.json")
    calibration = synth.calibration(source="hardware")
    probe_hw.save_calibration(path, calibration)
    with open(path, encoding="utf-8") as handle:
        assert json.load(handle)["measured_hz"] == calibration["measured_hz"]


def test_calibration_template_has_required_fields():
    calibration = probe_hw.calibration_template(999987.0, requested_hz=1000000,
                                                board="maixcam2", software="x")
    for key in ("source", "id", "board", "software", "pin", "mode", "block_bytes",
                "requested_hz", "measured_hz", "time_order_verified", "spi_bit_order",
                "uart_data_order", "created"):
        assert key in calibration
    assert calibration["mode"] == 0 and calibration["bits"] == 8
    assert calibration["uart_data_order"] == "lsb"


# ---------------------------------------------------------------- 应用入口
def test_runner_disabled_never_touches_hardware(tmp_path):
    def factory():                     # 真被调用就说明开关没生效
        raise AssertionError("关闭时不该初始化 SPI")

    runner = probe_hw.ProbeRunner.from_config({"ee_probe_enabled": False},
                                              device_factory=factory)
    assert runner.enabled is False
    result = runner.measure()
    assert result["measurement"]["status"] == "error"
    assert result["measurement"]["reason"] == "disabled"
    assert result["summary"]["values"] == {}


def test_runner_needs_calibration_file(tmp_path, monkeypatch):
    monkeypatch.setenv("PINEACAM_EE_PROBE_ENABLED", "1")
    runner = probe_hw.ProbeRunner.from_config({"ee_probe_enabled": True,
                                               "ee_probe_calibration": ""})
    assert runner.enabled is False
    assert runner.calibration_error == "calibration_missing"
    assert runner.measure()["measurement"]["reason"] == "calibration_missing"


def test_runner_measures_with_fake_device(tmp_path):
    path, calibration = hardware_calibration(tmp_path)
    device = probe_hw.FakeDevice(blocks=blocks(baud=9600))
    runner = probe_hw.ProbeRunner(calibration=calibration, device_factory=lambda: device)
    result = runner.measure(receiver_info={"ok": True, "baud": 115200, "switched": False})
    assert result["measurement"]["status"] == "ok"
    assert result["summary"]["match"] is False
    assert result["capture"]["status"] == "ok"
    image = runner.waveform(result["capture"]["blocks"])
    assert image and len(image) <= 440
    assert result["measurement"]["values"]["baud_bd"] == pytest.approx(9600, rel=0.03)


def test_runner_cancel_becomes_not_checked(tmp_path):
    _, calibration = hardware_calibration(tmp_path)
    cancel = threading.Event()
    device = probe_hw.FakeDevice(blocks=blocks(baud=9600),
                                 on_call=lambda index: cancel.set() if index == 0 else None)
    runner = probe_hw.ProbeRunner(calibration=calibration, device_factory=lambda: device)
    result = runner.measure(cancel=cancel)
    assert result["measurement"]["status"] == "not_checked"
    assert result["measurement"]["reason"] == "cancelled"
    assert result["measurement"]["values"] == {}


def test_runner_timeout_keeps_evidence_but_no_values(tmp_path):
    _, calibration = hardware_calibration(tmp_path)
    clock = FakeClock()
    device = probe_hw.FakeDevice(blocks=[synth.constant_block(1)],
                                 on_call=lambda index: clock.step(0.05))
    runner = probe_hw.ProbeRunner(calibration=calibration, device_factory=lambda: device,
                                  clock=clock)
    runner.budget_s = 0.01
    result = runner.measure()
    assert result["measurement"]["status"] in ("not_checked", "error")
    assert result["measurement"]["values"] == {}
    assert result["measurement"]["reason"] in ("timeout", "idle")


def test_runner_captures_without_calibration_for_wiring_check(tmp_path):
    """开关打开但没校准：照样采原始块做接线自检，但一个数值都不给。"""
    device = probe_hw.FakeDevice(blocks=blocks(baud=9600))
    runner = probe_hw.ProbeRunner(calibration_error="calibration_missing",
                                  device_factory=lambda: device)
    result = runner.measure()
    assert result["measurement"]["status"] == "error"
    assert result["measurement"]["reason"] == "calibration_missing"
    assert result["measurement"]["values"] == {}
    assert result["capture"]["status"] == "ok"
    assert len(result["capture"]["blocks"]) == probe_hw.MAX_BLOCKS
    assert result["stats"] and result["stats"][0]["edges"] > 0
    assert "边沿" in result["stats"][0]["text"]
    assert runner.waveform(result["capture"]["blocks"])


def test_runner_disabled_does_not_capture(tmp_path):
    def factory():
        raise AssertionError("关闭时不该碰设备")

    runner = probe_hw.ProbeRunner(calibration_error="disabled", device_factory=factory,
                                  capture_enabled=False)
    result = runner.measure()
    assert result["capture"] is None
    assert result["stats"] == []
    assert result["measurement"]["reason"] == "disabled"


def test_stats_flag_constant_levels(tmp_path):
    runner = probe_hw.ProbeRunner(calibration_error="calibration_missing")
    high = runner._stats([synth.constant_block(1)])
    low = runner._stats([synth.constant_block(0)])
    assert "一直高电平" in high[0]["text"]
    assert "一直低电平" in low[0]["text"]
    assert high[0]["edges"] == 0


def test_known_square_calibration_is_accepted_by_app():
    calibration = synth.calibration(source="known_square")
    calibration["verified"] = True
    calibration["time_order_verified"] = True
    probe_hw.verify_calibration(calibration)      # 不抛异常即可


def test_known_square_calibration_still_needs_signing():
    calibration = synth.calibration(source="known_square")
    calibration["verified"] = False
    with pytest.raises(probe_hw.ProbeError) as info:
        probe_hw.verify_calibration(calibration)
    assert info.value.reason == "calibration_unverified"


@pytest.mark.parametrize("length", [51, 54, 8192])
def test_real_spi_rejects_dangerous_length(length):
    """真机实测会崩内核的长度：默认必须在碰设备前直接拒绝。"""
    from maix import spi

    before = len(spi.SPI.calls) if hasattr(spi.SPI, "calls") else 0
    with pytest.raises(probe_hw.ProbeError) as info:
        probe_hw.RealSpi(block_bytes=length).open()
    assert info.value.reason == "unsafe_block_length"
    assert "崩溃" in info.value.message
    if hasattr(spi.SPI, "calls"):
        assert len(spi.SPI.calls) == before


@pytest.mark.parametrize("length", [48, 50, 52, 4096])
def test_real_spi_accepts_safe_length(length):
    device = probe_hw.RealSpi(block_bytes=length)
    device.open()
    assert device.tx == bytes(length)
    device.close()


def test_allow_unsafe_is_explicit():
    device = probe_hw.RealSpi(block_bytes=8192, allow_unsafe=True)
    device.open()                       # 只有 bench --allow-unsafe 才会走到这里
    device.close()


def test_runner_reports_unsafe_length_instead_of_measuring():
    runner = probe_hw.ProbeRunner(device_factory=lambda: probe_hw.RealSpi(block_bytes=8192))
    result = runner.measure()
    assert result["measurement"]["status"] == "error"
    assert result["measurement"]["reason"] == "unsafe_block_length"
    assert result["measurement"]["values"] == {}
    assert "崩溃" in result["summary"]["message"]
    assert result["capture"]["status"] == "error"
