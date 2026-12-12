"""T3：提问记录落盘、失败不影响回答、离线回放与 answer.json 一致。"""
import importlib.util
import json
from pathlib import Path

import pytest

from embedeye import pipeline, records

ROOT = Path(__file__).resolve().parents[1]
JPEG = b"\xff\xd8photo-bytes\xff\xd9"
REPLY = "【结论】\nLED 的 GPIO 时钟没使能\n【可能原因】\nRCC 没开；引脚复用错了\n【检查步骤】\n1. 看 RCC->APB2ENR 第 3 位\n2. 重新生成代码\n【口播】先开 GPIOA 时钟"


class FakeClient:
    key = "k"

    def __init__(self, reply=REPLY):
        self.reply = reply
        self.calls = 0

    def complete(self, model, messages, max_tokens=600, images=None):
        self.calls += 1
        return self.reply


def make_result(question="灯不亮，帮我看下接线", serial="[dbg] RCC->APB2ENR=0x00000000\r\n"):
    return pipeline.diagnose(FakeClient(), None, question, JPEG, serial_text=serial, use_kb=False)


def load_replay_module():
    spec = importlib.util.spec_from_file_location("ee_replay", ROOT / "tools" / "replay.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_record_roundtrip(tmp_path):
    result = make_result()
    directory = records.new_dir(str(tmp_path / "data"), tag="F01-A-r1")
    assert records.save(directory, "灯不亮，帮我看下接线", result, jpeg=JPEG,
                        serial_text="[dbg] ok\r\n", baud=115200, baud_switched=True, use_kb=False)

    rec = records.load(directory)
    meta = rec["meta"]
    assert meta["format"] == records.FORMAT_VERSION
    assert meta["question"] == "灯不亮，帮我看下接线"
    assert meta["model"] == result.model
    assert meta["serial_baud"] == 115200
    assert meta["serial_baud_switched"] is True
    assert meta["use_kb"] is False
    assert meta["elapsed_s"] >= 0
    assert "commit" in meta
    assert rec["photo"] == JPEG
    assert rec["response"].strip() == REPLY
    assert rec["serial"] == "[dbg] ok\r\n"
    assert rec["answer"]["conclusion"] == "LED 的 GPIO 时钟没使能"
    assert rec["answer"]["steps"][0].startswith("看 RCC->APB2ENR")
    assert "messages" in rec["messages"] and "kb_snippets" in rec["messages"]
    assert "base64" not in json.dumps(rec["messages"], ensure_ascii=False)


def test_record_write_failure_does_not_raise(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    result = make_result()
    assert records.save(str(blocker / "records" / "x"), "q", result) is False


def test_offline_replay_matches_answer_json(tmp_path):
    replay = load_replay_module()
    directory = records.new_dir(str(tmp_path / "data"))
    records.save(directory, "灯不亮，帮我看下接线", make_result(), jpeg=JPEG)

    lines = []
    assert replay.replay_offline(directory, out=lines.append) is True
    assert any("完全一致" in line for line in lines)

    path = Path(directory) / "answer.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["conclusion"] = "被人改过的结论"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    assert replay.replay_offline(directory, out=lines.append) is False
    assert any("不一致" in line for line in lines)


def test_legacy_record_without_answer_json_still_replays(tmp_path):
    """只有 response.txt 的旧记录也要能回放，只是没法逐字段比对。"""
    replay = load_replay_module()
    directory = Path(tmp_path) / "old"
    directory.mkdir()
    (directory / "response.txt").write_text(REPLY, encoding="utf-8")
    assert replay.replay_offline(str(directory), out=lambda *_: None) is True


def test_live_replay_needs_photo_and_key(tmp_path, monkeypatch):
    replay = load_replay_module()
    empty = Path(tmp_path) / "empty"
    empty.mkdir()
    (empty / "response.txt").write_text(REPLY, encoding="utf-8")
    monkeypatch.setenv("MODELBEST_API_KEY", "")
    monkeypatch.setenv("PINEACAM_CONFIG", str(tmp_path / "missing.json"))
    assert replay.replay_live(str(empty), out=lambda *_: None) is False

    with_photo = records.new_dir(str(tmp_path / "data"))
    records.save(with_photo, "灯不亮", make_result())
    (Path(with_photo) / "photo.jpg").write_bytes(JPEG)
    assert replay.replay_live(with_photo, out=lambda *_: None) is False   # 没有 Key


def test_board_saves_record(app, tmp_path):
    """板上提问后 data/records/<时间戳>/ 里六件东西齐全。"""
    from support import FakeClient as AppFakeClient, wait_until, write_jpeg

    app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    app.client = AppFakeClient()
    app.begin_question("这个报错是什么意思")
    assert wait_until(lambda: not app.busy and app.answer is not None, 3.0)

    record_root = Path(app.data_dir) / "records"
    assert record_root.is_dir()
    dirs = [p for p in record_root.iterdir() if p.is_dir()]
    assert len(dirs) == 1
    saved = records.load(str(dirs[0]))
    assert saved["meta"]["question"] == "这个报错是什么意思"
    assert saved["photo"]
    assert set(saved["answer"]) == {"conclusion", "causes", "steps", "oral"}


@pytest.mark.parametrize("question_text", ["这个报错是什么意思", "下一步该做什么"])
def test_record_failure_keeps_answer(app, tmp_path, question_text):
    """记录写不进去时回答照常显示。"""
    app.auto_image = str(write_jpeg_for(tmp_path))
    app.client = FakeClient()
    blocked = tmp_path / "blocked"
    blocked.write_text("x", encoding="utf-8")
    app.data_dir = str(blocked)                    # records/ 建不出来

    from support import wait_until
    app.begin_question(question_text)
    assert wait_until(lambda: not app.busy, 3.0)
    assert app.answer is not None
    assert app.error == ""


def write_jpeg_for(tmp_path):
    from support import write_jpeg
    return write_jpeg(tmp_path / "q.jpg")
