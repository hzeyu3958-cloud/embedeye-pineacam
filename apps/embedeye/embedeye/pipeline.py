"""诊断流程本体：组装提示词、调用模型、解析回答。

板端界面、离线回放（tools/replay.py）和评测（tools/eval.py）都走 diagnose 这一条路径，
三组对比（A 只拍照 / B 加知识库 / C 再加串口）就是给这里的参数换值。

本模块不 import maix，电脑上可以直接跑。
"""
import time
from dataclasses import dataclass, field

from . import answer as ans
from . import router

SERIAL_LIMIT = 1500            # 串口段最多保留末尾这么多字符：关键信息通常在最后几行


@dataclass
class Result:
    answer: "ans.Answer"
    intent: str = "other"
    intent_label: str = ""
    kb_snippets: list = field(default_factory=list)
    messages: list = field(default_factory=list)
    raw_response: str = ""
    model: str = ""
    elapsed_s: float = 0.0
    question: str = ""
    used_image: bool = False
    serial_chars: int = 0


def serial_excerpt(text, limit=SERIAL_LIMIT):
    """取串口快照的末尾 limit 个字符；没有内容时返回空串。"""
    text = (text or "").strip("\x00 \t\r\n")
    if not text:
        return ""
    return text[-limit:]


def retrieval_query(question, intent_label):
    """知识库检索词：只用问题 + 意图标签。

    B、C 两组必须用同一份检索词，串口内容绝不能拼进来，否则对比就不公平。
    """
    return f"{question} {intent_label}".strip()


def diagnose(client, kb, question, jpeg=None, serial_text="", use_kb=True, history=(),
             model=None, max_tokens=600):
    """一次完整的诊断：问题 + 照片 +（可选）知识库/串口 → Result。

    client 需要提供 complete(model, messages, max_tokens=..., images=[jpeg])。
    """
    model = model or ans.MODEL
    started = time.monotonic()
    intent, info = router.classify(question)
    label = info["label"]
    snippets = []
    if use_kb and kb is not None and intent != "notes":
        snippets = kb.search(retrieval_query(question, label))
    use_image = bool(info.get("image")) and jpeg is not None
    serial = serial_excerpt(serial_text)
    messages = ans.build_messages(question, label, router.FOCUS.get(intent, ""), snippets,
                                 list(history), has_image=use_image, serial_text=serial)
    raw = client.complete(model, messages, max_tokens=max_tokens,
                          images=[jpeg] if use_image else None)
    elapsed = time.monotonic() - started
    return Result(answer=ans.parse(raw), intent=intent, intent_label=label, kb_snippets=snippets,
                  messages=messages, raw_response=(raw or "").strip(), model=model,
                  elapsed_s=elapsed, question=question, used_image=use_image,
                  serial_chars=len(serial))
