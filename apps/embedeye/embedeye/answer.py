"""答案生成：组织提示词，并把模型输出解析成“结论 / 可能原因 / 检查步骤 / 口播”。

输出格式在真机上验证过：MiniCPM-V-4.7-35B-A3B 四次调用四个标记全部齐全，耗时 2.5~3.5s。
解析做得宽容：标记缺失时退回“首行当结论、数字开头当步骤”，界面不会因此空白。
"""
import re
from dataclasses import dataclass, field

MODEL = "MiniCPM-V-4.7-35B-A3B"

SYSTEM = (
    "你是嵌入式实验现场的 AI 助教 EmbedEye，服务对象是做单片机、C 语言、STM32、FreeRTOS、"
    "电路接线实验的学生和工程师。\n"
    "回答规则：\n"
    "1. 先给结论，再列可能原因，后给检查步骤（3到5条，每条一句话，用户可以照着做）。\n"
    "2. 只依据【画面】【问题】【知识库】【最近的问答】回答。画面看不清、或里面没有相关内容时直接说明，"
    "绝不编造看到了什么；硬件判断一律用“可能原因 + 检查建议”的说法。\n"
    "3. 只用中文（专有名词、函数名、报错原文保留原文），不用 Markdown 符号。\n"
    "4. 严格按下面的格式输出，不要有任何其他内容：\n"
    "【结论】一句话\n"
    "【可能原因】用分号分隔，2到4条\n"
    "【检查步骤】\n1. \n2. \n3. \n"
    "【口播】用一两句口语说出结论和最要紧的第一步，不超过60字"
)


@dataclass
class Answer:
    conclusion: str = ""
    causes: list = field(default_factory=list)
    steps: list = field(default_factory=list)
    oral: str = ""
    raw: str = ""

    def is_empty(self):
        return not (self.conclusion or self.steps)


def _clean(s):
    s = re.sub(r"[*`#>]+", "", s)
    return re.sub(r"[ \t]+", " ", s).strip()


def _split_block(title, text):
    """取【标题】到下一个【标记】之间的内容；title 可以用 | 列出多个别名。"""
    m = re.search(r"【\s*(?:" + title + r")\s*】(.*?)(?=【[^】]*】|\Z)", text, re.S)
    return m.group(1).strip() if m else ""


def _items(block):
    out = []
    for line in re.split(r"(?m)^\s*(?:\d+[.、)）]|[-•])\s*|;\s*|；\s*|等[；;]?\s*$", block):
        line = _clean(line)
        if line and line not in ("等",):
            out.append(line)
    return out


def build_messages(question, intent, focus, kb_snippets, history, has_image=True):
    parts = [f"【问题】{question}", f"【问题类型】{intent}"]
    if focus:
        parts.append(f"【回答重点】{focus}")
    parts.append("【画面】" + ("见附图，是用户眼前的实验现场。" if has_image else "这次没有画面，不要假设看到了任何东西。"))
    if kb_snippets:
        parts.append("【知识库】\n" + "\n\n".join(kb_snippets))
    if history:
        parts.append("【最近的问答】\n" + "\n".join(history))
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": "\n\n".join(parts)}]


def parse(text):
    text = (text or "").strip()
    a = Answer(raw=text)
    a.conclusion = _clean(_split_block("结论", text))
    a.causes = _items(_split_block("可能原因|原因", text))
    a.steps = _items(_split_block("检查步骤|步骤|操作步骤|建议", text))
    a.oral = _clean(_split_block("口播", text))
    if not a.conclusion:                       # 退路：首个非空行当结论
        for line in text.split("\n"):
            if line.strip():
                a.conclusion = _clean(re.sub(r"^【[^】]*】", "", line))
                break
    if not a.steps:
        a.steps = _items(text)
    if not a.oral:
        a.oral = a.conclusion
    if not a.causes:
        a.causes = ["见检查步骤"]
    return a
