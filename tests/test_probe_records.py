"""T5/探针：原始块存档、根 meta 索引、旧记录兼容、离线重算与损坏检测。"""
import importlib.util
import json
import os
from pathlib import Path

import pytest

from embedeye import probe, records
from probe_support import blocks, synth

ROOT = Path(__file__).resolve().parents[1]
CAL = synth.calibration()
REPLY = "【结论】\n两边速率不匹配\n【可能原因】\n接收端配置错了\n【检查步骤】\n1. 把接收端改成 9600\n【口播】接收端速率不对"


def load_replay_module():
    spec = importlib.util.spec_from_file_location("ee_replay_probe", ROOT / "tools" / "replay.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build(directory, baud=9600, receiver=115200):
    source = blocks(baud=baud)
    capture = {"status": "ok", "reason": "", "block_bytes": 4096, "blocks": source,
               "transfers": len(source), "elapsed_s": 0.02}
    measurement = probe.measure_uart(source, CAL)
    summary = probe.summarize_probe(measurement, {"ok": True, "baud": receiver,
                                                  "switched": False})
    saved = records.save_probe(str(directory), capture, measurement, calibration=CAL,
                               summary=summary, question="测一下串口波特率",
                               request_id="20261214_120000_probe")
    return saved, capture, measurement, summary


def test_probe_record_layout(tmp_path):
    directory = tmp_path / "record"
    saved, capture, measurement, summary = build(directory)
    assert saved["ok"] is True
    files = sorted(os.listdir(directory / "probe"))
    assert files == ["measurement.json", "meta.json", "raw-0001.bin", "raw-0002.bin",
                     "raw-0003.bin"]

    for original, name in zip(capture["blocks"],
                              ("raw-0001.bin", "raw-0002.bin", "raw-0003.bin")):
        assert (directory / "probe" / name).read_bytes() == original["raw"]

    meta = json.loads((directory / "probe" / "meta.json").read_text(encoding="utf-8"))
    assert meta["format"] == records.PROBE_FORMAT
    assert meta["request"] == "20261214_120000_probe"
    assert meta["source"] == "synthetic"
    assert meta["bit_order"] == {"spi": "msb", "uart": "lsb"}
    assert meta["calibration"]["measured_hz"] == CAL["measured_hz"]
    assert meta["capture"]["status"] == "ok"
    assert [block["file"] for block in meta["blocks"]] == ["raw-0001.bin", "raw-0002.bin",
                                                           "raw-0003.bin"]
    for entry, original in zip(meta["blocks"], capture["blocks"]):
        assert entry["sha256"] == records.sha256(original["raw"])
        assert entry["expected_len"] == 4096
        assert entry["got_len"] == 4096
        assert entry["started_ns"] is not None and entry["ended_ns"] is not None
        assert entry["error"] == ""

    saved_measurement = json.loads((directory / "probe" / "measurement.json")
                                   .read_text(encoding="utf-8"))
    assert saved_measurement["status"] == "ok"
    assert saved_measurement["values"] == measurement["values"]
    assert saved_measurement["summary"]["match"] is False


def test_root_meta_gets_probe_index_and_keeps_old_keys(tmp_path):
    directory = tmp_path / "record"
    directory.mkdir()
    (directory / "meta.json").write_text(json.dumps({
        "format": records.FORMAT_VERSION, "question": "之前的体检", "intent": "checkup",
        "serial_baud": 115200, "checkup_after": [{"name": "串口"}]}), encoding="utf-8")
    build(directory)
    meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
    assert meta["intent"] == "checkup" and meta["serial_baud"] == 115200
    assert meta["checkup_after"][0]["name"] == "串口"
    assert meta["probe"]["dir"] == "probe"
    assert meta["probe"]["status"] == "ok"
    assert meta["probe"]["values"]["baud_bd"] == pytest.approx(9600, rel=0.03)


def test_probe_only_record_creates_meta(tmp_path):
    directory = tmp_path / "record"
    build(directory)
    meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
    assert meta["question"] == "测一下串口波特率"
    assert meta["intent"] == "probe"
    assert "commit" in meta


def test_probe_record_has_no_fake_model_answer(tmp_path):
    directory = tmp_path / "record"
    build(directory)
    assert not (directory / "response.txt").exists()
    assert not (directory / "answer.json").exists()
    assert not (directory / "photo.jpg").exists()


def test_write_failure_returns_not_ok(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    saved, _capture, _measurement, _summary = (None, None, None, None)
    source = blocks(baud=9600, count=1)
    saved = records.save_probe(str(blocker / "probe"), {"blocks": source},
                               probe.measure_uart(source, CAL), calibration=CAL)
    assert saved["ok"] is False


def test_old_record_without_probe_loads_normally(tmp_path):
    directory = tmp_path / "old"
    directory.mkdir()
    (directory / "meta.json").write_text(json.dumps({"question": "旧问题"}), encoding="utf-8")
    (directory / "response.txt").write_text(REPLY, encoding="utf-8")
    assert records.load_probe(str(directory)) is None
    replay = load_replay_module()
    assert replay.replay_offline(str(directory), out=lambda *_: None) is True
    assert replay.replay_probe(str(directory), out=lambda *_: None) is False


def test_replay_reproduces_measurement(tmp_path):
    directory = tmp_path / "record"
    build(directory)
    replay = load_replay_module()
    lines = []
    assert replay.replay_probe(str(directory), out=lines.append) is True
    text = "\n".join(lines)
    assert "模拟" in text
    assert "9600" in text
    assert "一致" in text


def test_replay_not_checked_is_also_consistent(tmp_path):
    directory = tmp_path / "record"
    source = synth.broken_stop_bits()
    capture = {"status": "ok", "blocks": source, "block_bytes": 4096}
    measurement = probe.measure_uart(source, CAL)
    records.save_probe(str(directory), capture, measurement, calibration=CAL,
                       summary=probe.summarize_probe(measurement, None))
    replay = load_replay_module()
    assert replay.replay_probe(str(directory), out=lambda *_: None) is True


def test_replay_detects_modified_block(tmp_path):
    directory = tmp_path / "record"
    build(directory)
    path = directory / "probe" / "raw-0002.bin"
    data = bytearray(path.read_bytes())
    data[10] ^= 0xFF
    path.write_bytes(bytes(data))
    replay = load_replay_module()
    lines = []
    assert replay.replay_probe(str(directory), out=lines.append) is False
    assert any("SHA-256" in line for line in lines)


def test_replay_detects_missing_block(tmp_path):
    directory = tmp_path / "record"
    build(directory)
    (directory / "probe" / "raw-0003.bin").unlink()
    replay = load_replay_module()
    lines = []
    assert replay.replay_probe(str(directory), out=lines.append) is False
    assert any("长度" in line or "SHA-256" in line for line in lines)


def test_replay_rejects_unknown_algorithm(tmp_path):
    directory = tmp_path / "record"
    build(directory)
    path = directory / "probe" / "measurement.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["algorithm"] = "uart-v9"
    path.write_text(json.dumps(data), encoding="utf-8")
    replay = load_replay_module()
    lines = []
    assert replay.replay_probe(str(directory), out=lines.append) is False
    assert any("算法版本" in line for line in lines)


def test_replay_detects_value_drift(tmp_path):
    directory = tmp_path / "record"
    build(directory)
    path = directory / "probe" / "measurement.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["values"]["baud_bd"] = 115200.0
    path.write_text(json.dumps(data), encoding="utf-8")
    replay = load_replay_module()
    lines = []
    assert replay.replay_probe(str(directory), out=lines.append) is False
    assert any("不一致" in line for line in lines)


def test_replay_does_not_modify_record(tmp_path):
    directory = tmp_path / "record"
    build(directory)
    before = {name: (directory / "probe" / name).read_bytes()
              for name in os.listdir(directory / "probe")}
    replay = load_replay_module()
    replay.replay_probe(str(directory), out=lambda *_: None)
    after = {name: (directory / "probe" / name).read_bytes()
             for name in os.listdir(directory / "probe")}
    assert before == after


def test_missing_measurement_file(tmp_path):
    directory = tmp_path / "record"
    build(directory)
    (directory / "probe" / "measurement.json").unlink()
    replay = load_replay_module()
    lines = []
    assert replay.replay_probe(str(directory), out=lines.append) is False
    assert any("measurement.json" in line for line in lines)
