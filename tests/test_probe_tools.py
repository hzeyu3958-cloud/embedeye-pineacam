"""工具契约：--help 不碰硬件、simulate 生成记录、capture/calibrate 必须声明接线、analyze 复算。"""
import importlib.util
import json
import os
from pathlib import Path

import pytest

from embedeye import probe_hw
from probe_support import synth, square_wave, square_wave_jitter

ROOT = Path(__file__).resolve().parents[1]


def load_tool():
    spec = importlib.util.spec_from_file_location(
        "ee_spi_probe", ROOT / "tools" / "spi_probe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def tool():
    return load_tool()


@pytest.fixture
def no_hardware(tool, monkeypatch):
    """任何真机设备构造都算失败。"""
    def factory(*args, **kwargs):
        raise AssertionError("这条命令不该碰硬件")
    monkeypatch.setattr(tool.probe_hw, "RealSpi", factory)


def test_help_without_arguments(tool, no_hardware, capsys):
    assert tool.main([]) == 0
    assert "simulate" in capsys.readouterr().out


def test_help_flag(tool, no_hardware):
    with pytest.raises(SystemExit) as info:
        tool.main(["--help"])
    assert info.value.code == 0


def test_simulate_then_replay(tool, no_hardware, tmp_path, capsys):
    out = str(tmp_path / "demo")
    assert tool.main(["simulate", "--baud", "9600", "--receiver-baud", "115200",
                      "--out", out]) == 0
    printed = capsys.readouterr().out
    assert "模拟" in printed and "9600" in printed and "115200" in printed
    assert "不匹配" in printed
    record = json.loads((Path(out) / "meta.json").read_text(encoding="utf-8"))
    assert record["probe"]["status"] == "ok"
    assert (Path(out) / "probe" / "raw-0001.bin").exists()

    replay_spec = importlib.util.spec_from_file_location("ee_replay2", ROOT / "tools" / "replay.py")
    replay = importlib.util.module_from_spec(replay_spec)
    replay_spec.loader.exec_module(replay)
    lines = []
    assert replay.replay_probe(out, out=lines.append) is True
    assert any("模拟" in line for line in lines)

    assert tool.main(["analyze", out]) == 0
    assert "9600" in capsys.readouterr().out


def test_simulate_refuses_to_overwrite(tool, no_hardware, tmp_path):
    out = tmp_path / "demo"
    out.mkdir()
    (out / "something.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit) as info:
        tool.main(["simulate", "--out", str(out)])
    assert info.value.code == 2


def test_capture_needs_explicit_wiring(tool, no_hardware, tmp_path):
    with pytest.raises(SystemExit) as info:
        tool.main(["capture", "--out", str(tmp_path / "raw")])
    assert info.value.code == 2


def test_capture_needs_calibration_or_bench(tool, no_hardware, tmp_path):
    with pytest.raises(SystemExit) as info:
        tool.main(["capture", "--external", "--out", str(tmp_path / "raw")])
    assert info.value.code == 2


def test_capture_bench_writes_raw_blocks(tool, monkeypatch, tmp_path, capsys):
    device = probe_hw.FakeDevice(blocks=synth.make_blocks(baud=9600))
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    out = str(tmp_path / "raw")
    assert tool.main(["capture", "--external", "--bench", "--out", out]) == 0
    printed = capsys.readouterr().out
    assert "调用耗时" in printed and "块间等待" in printed
    assert "未校准" in printed
    meta = json.loads((Path(out) / "probe" / "meta.json").read_text(encoding="utf-8"))
    assert len(meta["blocks"]) == probe_hw.MAX_BLOCKS
    measurement = json.loads((Path(out) / "probe" / "measurement.json")
                             .read_text(encoding="utf-8"))
    assert measurement["status"] == "not_checked"
    assert measurement["reason"] == "calibration_missing"


def test_calibrate_from_known_square_wave(tool, monkeypatch, tmp_path, capsys):
    device = probe_hw.FakeDevice(blocks=square_wave(freq=1000.0))
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    out = str(tmp_path / "bench")
    assert tool.main(["calibrate", "--loopback", "--freq", "1000000",
                      "--square-hz", "1000", "--out", out]) == 0
    printed = capsys.readouterr().out
    assert "已知方波" in printed
    calibration = json.loads((Path(out) / "calibration.json").read_text(encoding="utf-8"))
    assert abs(calibration["measured_hz"] - 1e6) / 1e6 < 0.03
    assert calibration["source"] == "hardware"
    assert calibration["verified"] is False          # 没有独立仪器：不签正式校准
    assert calibration["time_order_verified"] is False


def test_calibrate_with_reference_hz_signs_calibration(tool, monkeypatch, tmp_path, capsys):
    device = probe_hw.FakeDevice(blocks=square_wave(freq=1000.0))
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    out = str(tmp_path / "bench")
    assert tool.main(["calibrate", "--loopback", "--reference-hz", "999987",
                      "--time-order-verified", "--board", "maixcam2",
                      "--out", out]) == 0
    calibration = json.loads((Path(out) / "calibration.json").read_text(encoding="utf-8"))
    assert calibration["measured_hz"] == 999987
    assert calibration["verified"] is True and calibration["time_order_verified"] is True
    assert calibration["board"] == "maixcam2"
    assert "独立仪器实测" in calibration["note"]


def test_calibrate_without_reference_refuses(tool, monkeypatch, tmp_path, capsys):
    device = probe_hw.FakeDevice(blocks=synth.make_blocks(baud=9600))
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    assert tool.main(["calibrate", "--external", "--out", str(tmp_path / "bench")]) == 1
    assert "没有独立时基" in capsys.readouterr().out


def test_calibrate_requires_wiring(tool, no_hardware, tmp_path):
    with pytest.raises(SystemExit) as info:
        tool.main(["calibrate", "--reference-hz", "1000000"])
    assert info.value.code == 2


def test_timing_stats_reports_percentiles(tool):
    blocks = synth.make_blocks(baud=9600, blocks=3)
    for position, block in enumerate(blocks):
        block["started_ns"] = position * 40_000_000
        block["ended_ns"] = position * 40_000_000 + 32_768_000
    stats = tool.timing_stats(blocks, synth.calibration())
    assert stats["call_p50_ms"] == pytest.approx(32.768, abs=0.01)
    assert stats["gap_p50_ms"] == pytest.approx(7.232, abs=0.01)
    assert stats["throughput_hz"] == pytest.approx(8 * 4096 / 0.032768, rel=1e-3)
    assert stats["failed"] == 0 and stats["got_bytes"] == 3 * 4096


def test_bench_single_length_inline(tool, monkeypatch, tmp_path, capsys):
    device = probe_hw.FakeDevice(blocks=[{"raw": b"\x11" * 4096}])
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    out = str(tmp_path / "bench")
    assert tool.main(["bench", "--external", "--freqs", "1000000", "--lengths", "48",
                      "--repeat", "2", "--out", out]) == 0
    printed = capsys.readouterr().out
    assert "48 B" in printed and "OK" in printed
    data = json.loads((Path(out) / "bench.json").read_text(encoding="utf-8"))
    assert data["mode"] == "external"
    assert [row["length"] for row in data["rows"]] == [48]
    assert data["rows"][0]["ok"] and data["rows"][0]["echo_ok"] == 0


def test_bench_multi_pairs_use_one_child_each(tool, monkeypatch, tmp_path, capsys):
    """多档时逐档进子进程（板上同进程换块长会崩），这里替掉子进程核对汇总逻辑。"""
    calls = []

    def fake_child(args, freq, length, out=print):
        calls.append((freq, length))
        if length == 256:
            return {"freq": freq, "length": length, "ok": False,
                    "error": "进程崩溃（内核/驱动问题，这块长度不可用）"}
        return {"freq": freq, "length": length, "ok": True, "repeat": int(args.repeat),
                "echo_ok": 0, "echo_bad": 0, "first_diff": -1, "call_p50_ms": 1.0}

    monkeypatch.setattr(tool, "_bench_in_child", fake_child)
    out = str(tmp_path / "bench")
    assert tool.main(["bench", "--external", "--freqs", "1000000,2000000",
                      "--lengths", "48,256", "--repeat", "2", "--out", out]) == 1
    assert calls == [(1000000, 48), (1000000, 256), (2000000, 48), (2000000, 256)]
    printed = capsys.readouterr().out
    assert "FAIL" in printed and "进程崩溃" in printed
    data = json.loads((Path(out) / "bench.json").read_text(encoding="utf-8"))
    assert len(data["rows"]) == 4
    assert sum(1 for row in data["rows"] if row["ok"]) == 2


def test_bench_detects_short_length(tool, monkeypatch, capsys):
    device = probe_hw.FakeDevice(blocks=[{"raw": b"\x11" * 4096}], short_at=0, short_bytes=10)
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    assert tool.main(["bench", "--external", "--lengths", "256", "--repeat", "1"]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_bench_needs_wiring(tool, no_hardware):
    with pytest.raises(SystemExit) as info:
        tool.main(["bench", "--lengths", "48"])
    assert info.value.code == 2


def test_calibrate_signs_known_square_source(tool, monkeypatch, tmp_path, capsys):
    device = probe_hw.FakeDevice(blocks=square_wave(freq=1000.0))
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    out = str(tmp_path / "cal")
    assert tool.main(["calibrate", "--loopback", "--square-hz", "1000",
                      "--square-calibration", "--time-order-verified", "--out", out]) == 0
    assert "逐周期等长" in capsys.readouterr().out
    calibration = json.loads((Path(out) / "calibration.json").read_text(encoding="utf-8"))
    assert calibration["source"] == "known_square"
    assert calibration["verified"] is True and calibration["time_order_verified"] is True
    assert "逐周期等长" in calibration["note"]
    probe_hw.verify_calibration(calibration)      # 应用侧能接受


def test_calibrate_square_needs_wiring_proof(tool, monkeypatch, tmp_path, capsys):
    device = probe_hw.FakeDevice(blocks=square_wave(freq=1000.0))
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    assert tool.main(["calibrate", "--external", "--square-hz", "1000",
                      "--square-calibration", "--out", str(tmp_path / "cal")]) == 1
    assert "time-order-verified" in capsys.readouterr().out


def test_calibrate_rejects_nonuniform_square(tool, monkeypatch, tmp_path, capsys):
    device = probe_hw.FakeDevice(blocks=square_wave_jitter())
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    assert tool.main(["calibrate", "--external", "--square-hz", "1000",
                      "--square-calibration", "--time-order-verified",
                      "--out", str(tmp_path / "cal")]) == 1
    assert "不一样长" in capsys.readouterr().out


def test_calibrate_rejects_square_that_disagrees_with_requested_clock(tool, monkeypatch, tmp_path,
                                                                       capsys):
    """串口连续发 0x55 也是「逐周期等长」的方波：折算出的采样率离请求时钟太远，不能签。"""
    device = probe_hw.FakeDevice(blocks=synth.make_blocks(text=b"U" * 2000, baud=9600.0, blocks=1))
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    out = str(tmp_path / "cal")
    assert tool.main(["calibrate", "--external", "--square-hz", "1000", "--square-calibration",
                      "--time-order-verified", "--out", out]) == 1
    printed = capsys.readouterr().out
    assert "逐周期等长" in printed                    # 「等长」这一关它是过了的
    assert "请求时钟" in printed and "不写校准文件" in printed
    assert not (Path(out) / "calibration.json").exists()


@pytest.mark.parametrize("freq, exit_code", [(1200.0, 0), (1400.0, 1)])
def test_calibrate_clock_skew_bound(tool, monkeypatch, tmp_path, freq, exit_code):
    """上限留得宽（25%），只挡「接错信号」这种粗错：偏 17% 照常签发，偏 29% 拒绝。"""
    device = probe_hw.FakeDevice(blocks=square_wave(freq=freq))
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    out = str(tmp_path / "cal")
    code = tool.main(["calibrate", "--loopback", "--square-hz", "1000", "--square-calibration",
                      "--time-order-verified", "--out", out])
    assert code == exit_code
    assert (Path(out) / "calibration.json").exists() == (exit_code == 0)


def test_calibrate_saves_raw_blocks_as_evidence(tool, monkeypatch, tmp_path):
    """校准的证据要留下来：原始块 + 校准快照，以后能复算这个采样率是怎么来的。"""
    device = probe_hw.FakeDevice(blocks=square_wave(freq=1000.0))
    monkeypatch.setattr(tool.probe_hw, "RealSpi", lambda **kwargs: device)
    out = str(tmp_path / "cal")
    assert tool.main(["calibrate", "--loopback", "--square-hz", "1000", "--square-calibration",
                      "--time-order-verified", "--out", out]) == 0
    meta = json.loads((Path(out) / "probe" / "meta.json").read_text(encoding="utf-8"))
    assert len(meta["blocks"]) == 30                 # --blocks 默认 30
    assert (Path(out) / "probe" / meta["blocks"][0]["file"]).stat().st_size == probe_hw.BLOCK_BYTES
    assert meta["calibration"]["source"] == "known_square"
    assert meta["calibration"]["verified"] is True
    measurement = json.loads((Path(out) / "probe" / "measurement.json").read_text(encoding="utf-8"))
    assert measurement["uniform"] is True and measurement["periods"] > 0
