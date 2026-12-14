"""T4/探针：【探针】只加在显式测量请求上，只传摘要不传原始位流。"""
import pytest

from embedeye import answer, pipeline, probe
from probe_support import blocks, synth

CAL = synth.calibration()
REPLY = "【结论】两边速率不匹配\n【可能原因】接收端配错了\n【检查步骤】\n1. 把接收端改成 9600\n【口播】接收端速率不对"


class RecClient:
    key = "test-key"

    def __init__(self):
        self.calls = []

    def complete(self, model, messages, max_tokens=600, images=None):
        self.calls.append({"messages": [dict(item) for item in messages],
                           "images": bool(images)})
        return REPLY


def measured(baud=9600, receiver=115200, source=None):
    calibration = synth.calibration(source=source) if source else CAL
    measurement = probe.measure_uart(blocks(baud=baud), calibration)
    return probe.summarize_probe(measurement, {"ok": True, "baud": receiver, "switched": False})


def run(question="测一下串口波特率", probe_summary=None):
    client = RecClient()
    result = pipeline.diagnose(client, None, question, None, use_kb=False,
                               probe=probe_summary)
    return client, result


def content(client, index=-1):
    return client.calls[index]["messages"][-1]["content"]


def test_probe_section_only_when_requested():
    client, _result = run("测一下串口波特率")
    assert "【探针】" not in content(client)
    client2, result2 = run("测一下串口波特率", measured())
    assert "【探针】" in content(client2)
    assert result2.probe is not None


def test_probe_section_carries_measured_numbers():
    summary = measured()
    client, _ = run(probe_summary=summary)
    text = content(client)
    assert "9600" in text and "115200" in text
    assert "不匹配" in text


def test_probe_section_has_no_raw_bits():
    summary = measured()
    client, _ = run(probe_summary=summary)
    text = content(client)
    block = blocks(baud=9600, count=1)[0]["raw"]
    assert block.hex() not in text
    assert block[:32].hex() not in text
    section = text.split("【探针】", 1)[1]
    assert len(section) < 600          # 只放摘要，不放位流


def test_not_checked_only_gives_reason():
    summary = measured(baud=57600)
    assert summary["status"] != "ok"
    client, _ = run(probe_summary=summary)
    text = content(client)
    assert "【探针】" in text
    section = text.split("【探针】", 1)[1]
    assert "未检查" in section
    assert "发送实测" not in section       # 没测出来就不许给一个估计值
    assert "位宽" not in section


def test_synthetic_source_is_labelled():
    client, _ = run(probe_summary=measured(source="synthetic"))
    assert "模拟" in content(client)


def test_system_prompt_lists_probe_only_with_probe():
    assert "【探针】" not in answer.system_prompt(False)
    assert "【探针】" not in answer.system_prompt(True)
    with_probe = answer.system_prompt(True, True)
    assert "【探针】" in with_probe
    assert "不许改数值" in with_probe


def test_probe_never_sends_image_or_asks_model_to_measure():
    client, _ = run(probe_summary=measured())
    assert client.calls[-1]["images"] is False
    assert "不许自己编造波形" in client.calls[-1]["messages"][0]["content"]


def test_checkup_keeps_four_items_even_with_probe():
    client, result = run("检查一下板子", measured())
    assert result.intent == "checkup"
    text = content(client)
    assert "【探针】" not in text
    assert "【体检数据】" in text


def test_plain_serial_question_unchanged():
    client, result = run("串口乱码怎么办")
    assert "【探针】" not in content(client)
    assert result.probe is None
