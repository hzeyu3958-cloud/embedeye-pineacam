"""T1：诊断流程是纯函数，串口段、知识库开关、检索词都按任务书约定。"""
import sys

import pytest

from embedeye import answer, pipeline
from support import FakeClient, wait_until, write_jpeg

JPEG = b"\xff\xd8photo\xff\xd9"


class CapturingClient:
    key = "k"

    def __init__(self, reply="【结论】\n结论\n【可能原因】\n原因\n【检查步骤】\n1. 步骤"):
        self.calls = []
        self.reply = reply

    def complete(self, model, messages, max_tokens=600, images=None):
        self.calls.append({"model": model, "messages": messages, "images": images,
                           "max_tokens": max_tokens})
        return self.reply


class CountingKB:
    def __init__(self, snippets=("【知识库·LED 不亮】\n检查限流电阻",)):
        self.queries = []
        self.snippets = list(snippets)

    def search(self, query, limit=2, budget=520):
        self.queries.append(query)
        return self.snippets


def user_text(messages):
    return messages[-1]["content"]


def test_pipeline_does_not_import_maix():
    """pipeline 必须能在电脑上跑：AST 里不能出现 import maix。"""
    import ast
    import embedeye.pipeline as mod

    tree = ast.parse(open(mod.__file__, encoding="utf-8").read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "maix" not in imported


def test_result_fields():
    client, kb = CapturingClient(), CountingKB()
    r = pipeline.diagnose(client, kb, "帮我看看这个 LED 接线有没有问题", JPEG,
                          history=["问：上一个\n答：结论"], model="m1")
    assert isinstance(r, pipeline.Result)
    assert r.model == "m1"
    assert r.intent == "wiring"
    assert r.intent_label == "接线检查"
    assert r.raw_response.startswith("【结论】")
    assert r.answer.conclusion == "结论"
    assert r.kb_snippets == kb.snippets
    assert r.messages == client.calls[0]["messages"]
    assert r.used_image is True
    assert client.calls[0]["images"] == [JPEG]
    assert r.elapsed_s >= 0
    assert "【最近的问答】" in user_text(r.messages)


def test_no_kb_means_no_kb_section():
    client, kb = CapturingClient(), CountingKB()
    r = pipeline.diagnose(client, kb, "这个报错是什么意思", JPEG, use_kb=False)
    assert r.kb_snippets == []
    assert kb.queries == []
    assert "【知识库】" not in user_text(r.messages)


def test_serial_section_and_system_prompt():
    client = CapturingClient()
    r = pipeline.diagnose(client, CountingKB(), "串口打印是什么", JPEG,
                          serial_text="[boot] UART1 init ok\r\n[err] HAL_GPIO_Init failed")
    text = user_text(r.messages)
    assert "【串口】" in text
    assert "HAL_GPIO_Init failed" in text
    assert "【串口】" in r.messages[0]["content"], "系统提示词没有允许依据串口"
    assert r.serial_chars > 0


def test_no_serial_no_section():
    client = CapturingClient()
    r = pipeline.diagnose(client, CountingKB(), "下一步该做什么", JPEG, serial_text="   \n")
    assert "【串口】" not in user_text(r.messages)
    assert "【串口】" not in r.messages[0]["content"], "没有串口时系统提示词不该提串口"


def test_serial_tail_is_truncated():
    text = "A" * 4000 + "TAIL-关键行"
    excerpt = pipeline.serial_excerpt(text)
    assert len(excerpt) == pipeline.SERIAL_LIMIT
    assert excerpt.endswith("TAIL-关键行")
    assert "A" * 4000 not in excerpt


def test_retrieval_query_same_for_b_and_c():
    kb_b, kb_c = CountingKB(), CountingKB()
    question = "这个报错是什么意思"
    pipeline.diagnose(CapturingClient(), kb_b, question, JPEG, serial_text="", use_kb=True)
    pipeline.diagnose(CapturingClient(), kb_c, question, JPEG,
                      serial_text="[err] HardFault at 0x08001234", use_kb=True)
    assert kb_b.queries == kb_c.queries, "串口内容混进了检索词"
    assert kb_b.queries[0] == pipeline.retrieval_query(question, "报错分析")


def test_notes_intent_skips_kb():
    kb = CountingKB()
    r = pipeline.diagnose(CapturingClient(), kb, "把刚才的问题整理成笔记", JPEG)
    assert r.intent == "notes"
    assert r.kb_snippets == []
    assert kb.queries == []


def test_no_image_keeps_text_only():
    client = CapturingClient()
    r = pipeline.diagnose(client, CountingKB(), "下一步该做什么", None)
    assert r.used_image is False
    assert client.calls[0]["images"] is None
    assert "这次没有画面" in user_text(r.messages)


@pytest.mark.parametrize("serial", ["", "[boot] ready\r\nGPIOA clk = 0"])
def test_app_uses_pipeline(app, tmp_path, serial):
    """板端提问走 pipeline：结果里能看到知识库条目和串口字段。"""
    class Probe:
        def snapshot(self):
            return serial

        def full_snapshot(self):
            return serial

    app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    app.client = FakeClient()
    app.serial = Probe()
    app.begin_question("帮我看看这个接线有没有问题")
    assert wait_until(lambda: not app.busy and app.answer is not None, 3.0)
    assert app.last_result is not None
    assert app.last_result.serial_chars == len(serial.strip("\x00 \t\r\n"))
    assert app.last_result.kb_snippets, "B 组（有知识库）应当检索到条目"
    assert app.intent_label == "接线检查"


def test_system_prompt_keeps_format_rules():
    plain = answer.system_prompt(False)
    with_serial = answer.system_prompt(True)
    for text in (plain, with_serial):
        assert "【结论】" in text and "【可能原因】" in text and "【口播】" in text
    assert "【串口】" not in plain
    assert answer.SOURCES_NO_SERIAL in plain
    assert answer.SOURCES_SERIAL in with_serial
    assert "不许补全或编造" in with_serial
