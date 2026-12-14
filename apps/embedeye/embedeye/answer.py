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
    "2. 只依据{sources}回答。画面看不清、或里面没有相关内容时直接说明，"
    "绝不编造看到了什么；硬件判断一律用“可能原因 + 检查建议”的说法。\n"
    "3. 只用中文（专有名词、函数名、报错原文保留原文），不用 Markdown 符号。\n"
    "4. 严格按下面的格式输出，不要有任何其他内容：\n"
    "【结论】一句话\n"
    "【可能原因】用分号分隔，2到4条\n"
    "【检查步骤】\n1. \n2. \n3. \n"
    "【口播】用一两句口语说出结论和最要紧的第一步，不超过60字"
)

SOURCES_NO_SERIAL = "【画面】【问题】【知识库】【最近的问答】"
SOURCES_SERIAL = "【画面】【问题】【知识库】【最近的问答】【串口】"
SOURCES_PROBE = "【画面】【问题】【知识库】【最近的问答】【串口】【探针】"
SERIAL_RULE = (
    "\n5. 【串口】是目标板自己打印的内容，可以直接引用其中的行；里面没出现的报错、变量、寄存器值不许补全或编造。"
    "串口可能是乱码或波特率不对，看不出内容时就说看不出，不要猜。"
)
PROBE_RULE = (
    "\n6. 【探针】是相机在本地实测的数字结果（发送端位宽和速率），只能照抄数字和状态来作解释，"
    "不许改数值、不许换算成别的档位、不许从照片估读，也不许自己编造波形或测量卡片。"
    "状态是“未检查”时，只说明原因和下一步怎么做，绝不给一个估计值。"
)


def system_prompt(has_serial=False, has_probe=False):
    """有串口时才在系统提示词里列出【串口】，有探针结果时才列【探针】，免得模型去编。"""
    sources = SOURCES_PROBE if (has_probe and has_serial) else (
        SOURCES_SERIAL if has_serial else SOURCES_NO_SERIAL)
    text = SYSTEM.format(sources=sources)
    if has_serial:
        text += SERIAL_RULE
    if has_probe:
        text += PROBE_RULE
    return text


# 整板体检用的是另一套提示词：不用回答提问，只按四项出结论。
CHECKUP_SYSTEM = (
    "你是嵌入式实验现场的 AI 助教 EmbedEye，正在给一块开发板做整板体检。"
    "用户不需要提问，你只要照【体检数据】和【画面】出一份体检结果。\n"
    "规则：\n"
    "1. 【体检数据】是相机端已经测到的，可以直接引用；里面的数字、返回值、波特率不许改，也不许补。\n"
    "2. 【画面】里能看到的只有：板载 LED 和外接 LED 亮不亮、OLED 屏幕有没有显示。"
    "看不清就说看不清，绝不编造引脚、型号和寄存器值。\n"
    "3. 四项必须逐项给结论，状态只用“正常 / 异常 / 不确定”，后面跟一句证据。\n"
    "4. 只用中文（专有名词、函数名、寄存器名保留原文），不用 Markdown 符号。\n"
    "5. 严格按下面的格式输出，不要有任何其他内容：\n"
    "【结论】一句话说整块板能不能用\n"
    "【体检结果】串口：…；启动日志：…；指示灯：…；屏幕：…（一段话，用分号分隔四项，每项以名称开头）\n"
    "【建议】\n1. \n2. \n3. \n"
    "【口播】用一两句口语说出最要紧的一项，不超过60字"
)


def checkup_messages(question, evidence, has_image=True, before_text="", still_bad=False):
    """体检的消息：本地测到的四项证据 + 照片，要求模型逐项给结论。

    before_text 是自动复位**之前**那一轮测到的异常。复位后自然看不到按键才触发的故障，
    只给复位后的数据，模型就会说“没问题”，把刚才的故障掩盖掉；反过来复位后还有异常，
    也不能说“暂时正常”（still_bad=True）。
    """
    parts = [f"【体检请求】{question}",
             "【画面】" + ("见附图，是这块板当前的样子。" if has_image
                          else "这次没有画面，看不到灯和屏幕，只能依据体检数据。"),
             "【体检数据】相机端已测到（可直接引用，数字不要改）：\n" + evidence]
    if before_text and still_bad:
        parts.append(
            "【复位前】相机刚自动复位过这块板。复位之前这一轮测到：\n" + before_text +
            "\n上面的【体检数据】是复位之后测的，**仍然有异常**。结论必须写成“故障仍然存在”，"
            "说清复位没能解决；绝对不要写“暂时正常”或“没问题”。")
    elif before_text:
        parts.append(
            "【复位前】相机刚自动复位过这块板。复位之前这一轮测到：\n" + before_text +
            "\n上面的【体检数据】是复位之后的，这次没有异常。结论必须写成“暂时正常，复位前出现过 XX 异常”，"
            "不能因为复位后正常就说没问题；如果是按键、插拔、发命令这类动作才触发的故障，"
            "复位后自然看不到，要点明需要重做那个动作才能确认。")
    return [{"role": "system", "content": CHECKUP_SYSTEM},
            {"role": "user", "content": "\n\n".join(parts)}]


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
    """去掉 Markdown 装饰，但不动 C 代码：*p、p->len、#include <stdio.h> 原样保留。"""
    s = s.replace("**", "").replace("`", "")      # 只拆成对出现的加粗/行内代码
    s = re.sub(r"#{1,6}\s+", "", s)                # 行首/行内标题标记，要求后面跟空格
    s = re.sub(r"(?m)^\s*>\s?", "", s)              # 引用块
    return re.sub(r"[ \t]+", " ", s).strip()


def _split_block(title, text):
    """取【标题】到下一个【标记】之间的内容；title 可以用 | 列出多个别名。"""
    m = re.search(r"【\s*(?:" + title + r")\s*】(.*?)(?=【[^】]*】|\Z)", text, re.S)
    return m.group(1).strip() if m else ""


# 序号或圆点开头才算新的一条；“3.3V”这种小数不算
MARKER = re.compile(r"^\s*(?:(?:\d+)[.、)）](?!\d)|[-•])\s*")


def _split_semicolons(text):
    """按分号切，但括号里的分号不切：for(;;) 必须保持完整。"""
    parts, buf, depth = [], [], 0
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        if ch in "；;" and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def _take(items):
    out = []
    for item in items:
        item = _clean(item)
        if item and item not in ("等",):
            out.append(item)
    return out


def _split_causes(block):
    """可能原因：既可能是分号分隔的一行，也可能是带序号的几行。"""
    out = []
    for line in block.split("\n"):
        if not line.strip():
            continue
        m = MARKER.match(line)
        out += _split_semicolons(line[m.end():] if m else line)
    return _take(out)


def _split_list(block, skip=""):
    """检查步骤：只按序号切，续行并回上一条；整段没有序号时按行切。"""
    lines = [line.rstrip() for line in block.split("\n") if line.strip() and _clean(line) != skip]
    if not any(MARKER.match(line) for line in lines):
        return _take(lines)
    out = []
    for line in lines:
        m = MARKER.match(line)
        if m:
            out.append(line[m.end():])
        elif out:
            out[-1] += " " + line.strip()
        else:
            out.append(line.strip())
    return _take(out)


def build_messages(question, intent, focus, kb_snippets, history, has_image=True, serial_text="",
                   probe_text=""):
    parts = [f"【问题】{question}", f"【问题类型】{intent}"]
    if focus:
        parts.append(f"【回答重点】{focus}")
    parts.append("【画面】" + ("见附图，是用户眼前的实验现场。" if has_image else "这次没有画面，不要假设看到了任何东西。"))
    if kb_snippets:
        parts.append("【知识库】\n" + "\n\n".join(kb_snippets))
    if history:
        parts.append("【最近的问答】\n" + "\n".join(history))
    if serial_text:
        parts.append("【串口】目标板串口的最后一段输出（可能不完整、可能乱码）：\n" + serial_text)
    if probe_text:
        # 只放当次有效摘要（或未检查原因），原始位流不上模型
        parts.append("【探针】相机本地实测结果（数字不要改）：\n" + probe_text)
    return [{"role": "system", "content": system_prompt(bool(serial_text), bool(probe_text))},
            {"role": "user", "content": "\n\n".join(parts)}]


def parse(text):
    text = (text or "").strip()
    a = Answer(raw=text)
    a.conclusion = _clean(_split_block("结论", text))
    a.causes = _split_causes(_split_block("可能原因|原因|体检结果|分项结果", text))
    a.steps = _split_list(_split_block("检查步骤|步骤|操作步骤|建议", text))
    a.oral = _clean(_split_block("口播", text))
    if not a.conclusion:                       # 退路：首个非空行当结论
        for line in text.split("\n"):
            if line.strip():
                a.conclusion = _clean(re.sub(r"^【[^】]*】", "", line))
                break
    if not a.steps:
        a.steps = _split_list(text, skip=a.conclusion)
    if not a.oral:
        a.oral = a.conclusion
    if not a.causes:
        a.causes = ["见检查步骤"]
    return a
