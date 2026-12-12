"""记忆体：本次实验的问答上下文（供连续追问），以及学习笔记的生成与保存。

会话只存在内存里；笔记保存为 Markdown 文件，落在应用自己的数据目录里。
"""
import os
import re
import time


class Session:
    def __init__(self, max_turns=12):
        self.turns = []
        self.max_turns = max_turns

    def add(self, question, answer):
        self.turns.append({"q": question, "a": answer, "t": time.time()})
        self.turns = self.turns[-self.max_turns:]

    def context(self, last=3, chars=220):
        """给模型看的最近几轮，问 + 结论 + 首两条步骤。"""
        out = []
        for turn in self.turns[-last:]:
            a = turn["a"]
            brief = a.conclusion
            if a.steps:
                brief += "；" + "；".join(a.steps[:2])
            out.append(f"问：{turn['q']}\n答：{brief[:chars]}")
        return out

    def is_empty(self):
        return not self.turns

    def transcript(self):
        lines = []
        for i, turn in enumerate(self.turns, 1):
            a = turn["a"]
            lines.append(f"问题 {i}：{turn['q']}\n结论：{a.conclusion}")
            if a.causes:
                lines.append("可能原因：" + "；".join(a.causes))
            if a.steps:
                lines.append("检查步骤：\n" + "\n".join(f"- {s}" for s in a.steps))
            lines.append("")
        return "\n".join(lines)


NOTES_SYSTEM = (
    "你是嵌入式实验助教。把用户本次实验的问答记录整理成一份学习笔记，只用中文，不用 Markdown 标题符号。"
    "严格按下面的格式输出：\n"
    "【本次实验】一句话概括做了什么、遇到了什么问题\n"
    "【知识点】3到5条，每条一句话，写清概念和适用场景\n"
    "【错误原因】逐个问题写清楚根本原因\n"
    "【解决步骤】按顺序列出可复现的操作\n"
    "【下次注意】2到3条"
)


def notes_messages(transcript):
    return [{"role": "system", "content": NOTES_SYSTEM},
            {"role": "user", "content": "【问答记录】\n" + transcript}]


def parse_notes(text):
    text = (text or "").strip()
    order = ["本次实验", "知识点", "错误原因", "解决步骤", "下次注意"]
    blocks, pos = [], 0
    for name in order:
        m = re.search(r"【\s*" + name + r"\s*】(.*?)(?=【[^】]*】|\Z)", text, re.S)
        if m:
            body = re.sub(r"[*`#>]+", "", m.group(1)).strip()
            if body:
                blocks.append((name, body))
    if not blocks:
        blocks.append(("笔记", re.sub(r"[*`#>]+", "", text).strip()))
    return blocks


def to_markdown(blocks, created):
    lines = [f"# EmbedEye 学习笔记", "", f"时间：{time.strftime('%Y-%m-%d %H:%M', time.localtime(created))}", ""]
    for name, body in blocks:
        lines += [f"## {name}", "", body, ""]
    return "\n".join(lines)


def save_notes(markdown, data_dir):
    """保存到 <应用数据目录>/notes/，返回文件路径。"""
    notes_dir = os.path.join(data_dir, "notes")
    os.makedirs(notes_dir, exist_ok=True)
    path = os.path.join(notes_dir, time.strftime("%Y%m%d_%H%M%S") + ".md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(markdown)
    return path
