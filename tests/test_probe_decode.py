"""T2/探针：纯函数解码的盲测与拒绝用例。

生成器（tools/probe_synth.py）与解码器（embedeye/probe.py）不共享任何答案，
参考值只来自生成时给的 baud/fs 参数。
"""
import pytest

from embedeye import probe
from probe_support import blocks, square_wave, square_wave_jitter, synth

CAL = synth.calibration()


def measure(*args, **kwargs):
    return probe.measure_uart(blocks(*args, **kwargs), CAL)


# ---------------------------------------------------------------- 精度
@pytest.mark.parametrize("base", [9600, 115200])
@pytest.mark.parametrize("factor", [0.98, 0.99, 1.0, 1.01, 1.02])
def test_blind_measurement_within_three_percent(base, factor):
    baud = base * factor
    result = measure(baud=baud)
    assert result["status"] == "ok", result.get("message")
    error = abs(result["values"]["baud_bd"] - baud) / baud
    assert error <= 0.03, (result["values"], baud)
    assert set(result["values"]) == {"baud_bd", "bit_us"}
    assert result["schema"] == 1 and result["algorithm"] == "uart-v1"
    assert result["quality"]["valid_frames"] >= probe.MIN_FRAMES_TOTAL


def test_estimate_follows_offset_direction():
    """偏移方向要跟着生成值走，返回常量就过不了这条。"""
    low = measure(baud=9408)["values"]["baud_bd"]
    high = measure(baud=9792)["values"]["baud_bd"]
    assert low < 9600 < high
    assert abs(low - 9408) / 9408 <= 0.03
    assert abs(high - 9792) / 9792 <= 0.03


def test_two_rates_are_not_confused():
    slow = measure(baud=9600)["values"]["baud_bd"]
    fast = measure(baud=115200)["values"]["baud_bd"]
    assert abs(slow - 9600) / 9600 <= 0.03
    assert abs(fast - 115200) / 115200 <= 0.03


def test_fractional_samples_per_bit_not_rounded():
    """115200 在 1 MS/s 下是 8.68 点/位；四舍五入成 9 点会算成 111111。"""
    result = measure(baud=115200)
    samples_per_bit = 1e6 / result["values"]["baud_bd"]
    assert abs(samples_per_bit - 8.6806) < 0.05
    assert abs(result["values"]["bit_us"] - 8.68) < 0.02


def test_bit_us_matches_measured_rate():
    result = measure(baud=9600)
    assert result["values"]["bit_us"] == pytest.approx(1e6 / result["values"]["baud_bd"],
                                                       rel=1e-4)


def test_used_blocks_are_reported():
    result = measure(baud=9600)
    assert result["used_blocks"] == [1, 2, 3]
    assert result["quality"]["blocks_used"] == 3 and result["quality"]["blocks_skipped"] == 0


# ---------------------------------------------------------------- 拒绝
def test_rejects_unsupported_baud():
    result = measure(baud=57600)
    assert result["status"] != "ok"
    assert result["values"] == {}
    assert result["reason"] in ("rate_mismatch", "frame_errors")


def test_rejects_bad_stop_bits():
    result = probe.measure_uart(synth.broken_stop_bits(), CAL)
    assert result["status"] == "not_checked"
    assert result["reason"] == "bad_stop_bits"
    assert result["values"] == {}


@pytest.mark.parametrize("order", ["lsb"])
def test_rejects_reversed_sample_order(order):
    """打包顺序反了（解码当 msb 读）：位序错会让帧接不上，必须拒绝。"""
    result = probe.measure_uart(blocks(baud=9600, order=order), CAL)
    assert result["status"] == "not_checked"
    assert result["reason"] in ("frame_errors", "rate_mismatch", "implausible_text")


@pytest.mark.parametrize("byte", [0x55, 0xF0])
def test_repeated_character_is_not_a_valid_log(byte):
    result = probe.measure_uart(blocks(text=bytes([byte]) * 400, baud=115200), CAL)
    assert result["status"] == "not_checked"
    assert result["reason"] in ("repetitive_pattern", "frame_errors", "insufficient_edges")


@pytest.mark.parametrize("level", [1, 0])
def test_constant_level_is_idle_not_zero(level):
    raw = synth.constant_block(level=level)
    result = probe.measure_uart([raw, dict(raw, index=2)], CAL)
    assert result["status"] == "not_checked"
    assert result["reason"] == "idle"
    assert "一直" in result["message"]


def test_short_read_is_acquisition_error():
    block = blocks(baud=9600, count=1)[0]
    broken = dict(block, raw=block["raw"][:100], got_len=100)
    result = probe.measure_uart([broken, dict(broken, index=2)], CAL)
    assert result["status"] == "error"
    assert result["reason"] == "length_mismatch"


def test_block_error_field_is_respected():
    block = blocks(baud=9600, count=1)[0]
    result = probe.measure_uart([dict(block, error="short_read"),
                                 dict(block, index=2, error="device_error")], CAL)
    assert result["status"] == "error"
    assert result["reason"] == "short_read"


@pytest.mark.parametrize("patch, reason", [
    ({"measured_hz": None}, "calibration_invalid"),
    ({"measured_hz": 0}, "calibration_invalid"),
    ({"mode": 1}, "calibration_mode"),
    ({"bits": 7}, "calibration_bits"),
    ({"spi_bit_order": "middle"}, "unsupported_order"),
])
def test_invalid_calibration_reports_reason(patch, reason):
    calibration = dict(CAL)
    calibration.update(patch)
    result = probe.measure_uart(blocks(baud=9600), calibration)
    assert result["status"] == "error"
    assert result["reason"] == reason


def test_missing_calibration_is_error():
    result = probe.measure_uart(blocks(baud=9600), None)
    assert result["status"] == "error" and result["reason"] == "calibration_missing"


def test_calibration_block_length_mismatch():
    calibration = dict(CAL, block_bytes=2048)
    result = probe.measure_uart(blocks(baud=9600, block_bytes=4096), calibration)
    assert result["status"] != "ok"
    assert result["reason"] == "calibration_mismatch"


def test_no_blocks():
    result = probe.measure_uart([], CAL)
    assert result["status"] == "error" and result["reason"] == "no_blocks"


def test_needs_two_blocks():
    result = measure(baud=9600, count=1)
    assert result["status"] == "not_checked"
    assert result["reason"] == "blocks_missing"


def test_block_spread_rejected():
    mixed = blocks(baud=9600, count=1) + [dict(blocks(baud=9900, count=1)[0], index=2)]
    result = probe.measure_uart(mixed, CAL)
    assert result["status"] == "not_checked"
    assert result["reason"] in ("block_spread", "insufficient_frames")


def test_insufficient_frames_in_a_block():
    """每块只有一两个完整帧时不能报数（阈值集中定义，这里按常量取）。"""
    tiny = blocks(baud=115200, count=2, block_bytes=16)
    result = probe.measure_uart(tiny, synth.calibration(block_bytes=16))
    assert result["status"] != "ok"
    assert result["values"] == {}


def test_sample_rate_below_eight_points_per_bit():
    calibration = synth.calibration(fs=60000)
    result = probe.measure_uart(blocks(baud=9600, fs=60000), calibration)
    assert result["status"] == "not_checked"
    assert result["reason"] in ("insufficient_sample_rate", "short_block", "insufficient_edges")


def test_thresholds_are_centralised():
    assert probe.MIN_SAMPLES_PER_BIT == 8.0
    assert probe.MIN_BLOCKS == 2
    assert probe.MIN_FRAMES_PER_BLOCK == 3
    assert probe.MIN_FRAMES_TOTAL == 10
    assert probe.MAX_BLOCK_SPREAD == 0.02
    assert probe.MAX_RATE_DEVIATION == 0.10


# ---------------------------------------------------------------- 解包/位序
def test_unpack_orders_are_inverse():
    raw = bytes([0b10000001, 0b01111110])
    high = probe.unpack_samples(raw, "msb")
    low = probe.unpack_samples(raw, "lsb")
    assert high[:8] == b"\x01\x00\x00\x00\x00\x00\x00\x01"
    assert low[:8] == b"\x01\x00\x00\x00\x00\x00\x00\x01"
    assert low[8:] == b"\x00\x01\x01\x01\x01\x01\x01\x00"
    with pytest.raises(ValueError):
        probe.unpack_samples(raw, "middle")


def test_block_accepts_plain_bytes():
    raw = blocks(baud=9600, count=1)[0]["raw"]
    result = probe.analyze_uart_block(raw, CAL)
    assert result["status"] == "ok"
    assert result["index"] is None


# ---------------------------------------------------------------- 摘要
def test_summary_when_rates_differ():
    summary = probe.summarize_probe(measure(baud=9600), {"ok": True, "baud": 115200,
                                                         "switched": False})
    assert summary["match"] is False
    assert "不匹配" in summary["advice"]
    assert any("115200" in line for line in summary["lines"])
    assert summary["receiver"]["known"] is True


def test_summary_when_rates_match():
    summary = probe.summarize_probe(measure(baud=115200), {"ok": True, "baud": 115200,
                                                          "switched": True})
    assert summary["match"] is True
    assert summary["receiver"]["switched"] is True
    assert "一致" in summary["advice"]


def test_summary_does_not_guess_unknown_receiver():
    for info in (None, {}, {"baud": 0, "ok": False}, {"ok": False}):
        summary = probe.summarize_probe(measure(baud=9600), info)
        assert summary["match"] is None
        assert any("未知" in line for line in summary["lines"])


def test_summary_of_not_checked_has_no_values():
    bad = probe.measure_uart(synth.broken_stop_bits(), CAL)
    summary = probe.summarize_probe(bad, {"ok": True, "baud": 9600})
    assert summary["status"] == "not_checked"
    assert summary["values"] == {}
    assert summary["match"] is None
    assert "未检查" in summary["lines"][0]
    assert summary["message"]


# ---------------------------------------------------------------- 语音入口
@pytest.mark.parametrize("text, expected", [
    ("测一下串口波特率", True),
    ("帮我测串口速率", True),
    ("波特率是多少", True),
    ("串口乱码怎么办", False),
    ("这个报错是什么意思", False),
    ("", False),
])
def test_probe_request_detection(text, expected):
    assert probe.is_probe_request(text) is expected


# ---------------------------------------------------------------- 波形
def test_waveform_keeps_narrow_pulse():
    """降采样时窄脉冲不能被平均数抹掉：要给 glitch 标记。"""
    samples = [1] * 2000 + [0] * 2000 + [1] * 2000 + [0] + [1] * 2000
    packed = bytearray()
    for index in range(0, len(samples) - 7, 8):
        value = 0
        for bit in samples[index:index + 8]:
            value = (value << 1) | bit
        packed.append(value)
    runs = probe.waveform_runs(bytes(packed), CAL, max_runs=3)
    assert len(runs) <= 3
    assert any(glitch for _level, _count, glitch in runs)
    assert sum(count for _level, count, _glitch in runs) == len(samples) // 8 * 8


def test_waveform_runs_match_samples():
    raw = blocks(baud=115200, count=1)[0]["raw"]
    runs = probe.waveform_runs(raw, CAL)
    assert sum(count for _level, count, _glitch in runs) == len(raw) * 8
    assert {level for level, _count, _glitch in runs} <= {0, 1}


# ---------------------------------------------------------------- 台架方波
def test_measure_square_reads_known_frequency():
    result = probe.measure_square(square_wave(freq=1000.0), synth.calibration())
    assert result["status"] == "ok"
    assert abs(result["hz"] - 1000.0) / 1000.0 <= 0.03
    assert abs(result["duty"] - 0.5) <= 0.02


def test_measure_square_needs_edges():
    flat = [synth.constant_block(1), synth.constant_block(1, index=2)]
    result = probe.measure_square(flat, synth.calibration())
    assert result["status"] == "not_checked"
    assert result["hz"] is None


def test_signal_stats_finds_edges_without_calibration():
    raw = blocks(baud=9600, count=1)[0]["raw"]
    stats = probe.signal_stats(raw)
    assert stats["samples"] == len(raw) * 8
    assert stats["edges"] > 10
    assert stats["level"] == "toggling"
    assert 0.0 < stats["high_ratio"] < 1.0
    assert abs(stats["min_run"] - 104) <= 2          # 9600 在 1 MS/s 下每位 104.17 点
    assert "边沿" in probe.signal_text(stats)


def test_signal_stats_constant_level():
    high = probe.signal_stats(synth.constant_block(1)["raw"])
    assert high["level"] == "constant_high" and high["edges"] == 0
    assert "没波形" in probe.signal_text(high)
    assert probe.signal_stats(b"")["level"] == "empty"


def test_measure_square_rejects_nonuniform_periods():
    """周期忽长忽短的已知源不能当独立时基，不能拿它反推采样率。"""
    result = probe.measure_square(square_wave_jitter(), synth.calibration())
    assert result["status"] == "not_checked"
    assert result["reason"] == "square_not_uniform"
    assert result["hz"] is None and result["uniform"] is False
    assert result["max_spread"] > probe.MAX_SQUARE_SPREAD


def test_measure_square_accepts_even_periods():
    result = probe.measure_square(square_wave(freq=1000.0), synth.calibration())
    assert result["status"] == "ok"
    assert result["uniform"] is True
    assert result["max_spread"] <= probe.MAX_SQUARE_SPREAD
    assert result["periods"] >= probe.MIN_SQUARE_PERIODS
