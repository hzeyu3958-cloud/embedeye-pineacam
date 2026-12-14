"""探针测试的公共件：合成样本、假校准文件、假设备。

这里写的「硬件校准」只是给测试用的夹具：它让应用能走到采集分支，
绝不代表真机上量过。真实校准只能由 tools/spi_probe.py calibrate 在台架上签发。
"""
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_synth():
    """按文件加载生成器，保证它和 embedeye.probe 是两个独立模块。"""
    path = os.path.join(ROOT, "tools", "probe_synth.py")
    spec = importlib.util.spec_from_file_location("probe_synth_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("probe_synth_test", module)
    spec.loader.exec_module(module)
    return module


synth = load_synth()


def hardware_calibration(tmp_path, fs=1e6, block_bytes=4096, **extra):
    """写一份测试用「已核验」校准，返回 (路径, 校准 dict)。"""
    calibration = synth.calibration(fs=fs, block_bytes=block_bytes, source="hardware")
    calibration.update({"board": "maixcam2", "software": "test-build",
                        "verified": True, "time_order_verified": True,
                        "note": "测试夹具，不是真机校准"})
    calibration.update(extra)
    path = os.path.join(str(tmp_path), "calibration.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(calibration, handle, ensure_ascii=False, indent=2)
    return path, calibration


def blocks(baud=9600, fs=1e6, block_bytes=4096, count=3, seed=7, **kwargs):
    return synth.make_blocks(baud=baud, fs=fs, block_bytes=block_bytes, blocks=count,
                             seed=seed, **kwargs)


def square_wave(freq=1000.0, fs=1e6, block_bytes=4096, duty=0.5, count=2):
    """独立写一个方波，用来验 probe.measure_square（不复用生成器的相位/打包逻辑）。"""
    samples_per_period = fs / float(freq)
    out = []
    for index in range(int(count)):
        raw = bytearray()
        value = 0
        for position in range(int(block_bytes) * 8):
            phase = (position + index * 37) % samples_per_period
            bit = 1 if phase / samples_per_period < duty else 0
            value = (value << 1) | bit
            if position % 8 == 7:
                raw.append(value)
                value = 0
        out.append({"index": index + 1, "raw": bytes(raw), "expected_len": int(block_bytes),
                    "got_len": int(block_bytes), "started_ns": 0, "ended_ns": 0, "error": ""})
    return out


def square_wave_jitter(fs=1e6, block_bytes=4096, phases=(0.95, 1.15)):
    """周期忽长忽短的「假晶振」方波：用来证明非等长源不能当校准。"""
    samples = bytearray()
    index = 0
    while len(samples) < block_bytes * 8:
        period = int(round((fs / 1000.0) * phases[index % len(phases)]))
        samples += b"\x01" * (period // 2) + b"\x00" * (period - period // 2)
        index += 1
    raw = synth.pack(bytes(samples[:block_bytes * 8]), "msb")
    return [{"index": 1, "raw": raw, "expected_len": len(raw),
             "got_len": len(raw), "started_ns": 0, "ended_ns": 0, "error": ""}]
