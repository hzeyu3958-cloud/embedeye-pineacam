"""诊断流程本体：组装提示词、调用模型、解析回答。

板端界面、离线回放（tools/replay.py）和评测（tools/eval.py）都走 diagnose 这一条路径，
三组对比（A 只拍照 / B 加知识库 / C 再加串口）就是给这里的参数换值。

本模块不 import maix，电脑上可以直接跑。
"""
import re
import time
from dataclasses import dataclass, field

from . import answer as ans
from . import probe as probe_mod
from . import router

SERIAL_LIMIT = 1500            # 串口段最多保留末尾这么多字符：关键信息通常在最后几行
SERIAL_STALE_S = 3.0           # 这么久没有新数据，缓冲里的内容就不能当“现在”的状态
GARBLED_RATIO = 0.1            # 替换符超过这个比例就当波特率不对
FAULT_WORDS = ("HardFault", "Error_Handler", "task overflow", "assert", "CFSR", "HFSR")
CHECKUP_STAGES = ("查串口…", "查启动日志…", "看指示灯…", "看屏幕…")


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
    checkup: object = None         # 体检时是 Checkup，普通诊断时为 None
    reset: bool = False            # 体检发现异常时自动复位过目标板
    previous: object = None        # 复位前第一次体检的完整结果；复位后也不能丢
    sent_jpeg: object = None       # 复位后复查实际发出去的照片（记录用，和第一次不同）
    sent_serial: str = ""          # 复位后复查实际发出去的串口内容（记录用）
    probe: object = None           # 这次请求附带的探针摘要（只在“测串口”时非空）


@dataclass
class Checkup:
    """体检的本地结果：四项 (名称, 状态, 证据) + 给模型看的证据块。"""

    items: list = field(default_factory=list)
    text: str = ""
    serial_chars: int = 0

    def state(self, name):
        for item_name, state, _detail in self.items:
            if item_name == name:
                return state
        return ""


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


# ---------------------------------------------------------------- 整板体检
def _stage(callback, text):
    """把“正在查哪一项”报给界面；回调出错不能影响体检本身。"""
    if callback is None:
        return
    try:
        callback(text)
    except Exception:
        pass


def since_last_boot(text):
    """只保留最后一个 [boot] 之后的行（含这一行）。

    串口缓冲会一直留着旧日志：板子出过 HardFault、按复位恢复正常之后，
    老日志还在，照着它体检就会一直报异常。没打印过 [boot] 时才用整段。
    """
    lines = text.splitlines()
    start = 0
    for index, line in enumerate(lines):
        if "[boot]" in line:
            start = index
    return lines[start:]


def _serial_item(text, info):
    if not text.strip():
        if info is None:
            return ("串口", "未启用", "相机端没有开启串口采集，这一项没法查")
        if info.get("error"):
            return ("串口", "异常", str(info["error"])[:80])
        return ("串口", "异常", "没有收到任何数据：查目标板 TX→相机 RX、两边共地、板子有没有上电")
    bad = text.count("\ufffd")
    if bad / max(1, len(text)) > GARBLED_RATIO:
        return ("串口", "异常", "收到的内容不像正常文字，波特率可能不对")
    detail = "读到 %d 字符" % len(text.strip())
    if info and info.get("baud"):
        detail += "，波特率 %d" % int(info["baud"])
    if info and info.get("switched"):
        detail += "（自动切换过）"
    return ("串口", "正常", detail)


def _boot_item(text, lines):
    if not lines:
        return ("启动日志", "不确定", "没有串口内容，看不到启动日志")
    bad = [word for word in FAULT_WORDS if any(word in line for line in lines)]
    if bad:
        return ("启动日志", "异常", "日志里出现 " + "、".join(bad[:3]))
    boot = next((line for line in lines if "[boot]" in line), "")
    if not boot:
        return ("启动日志", "不确定", "有输出但没有 [boot] 行：可能没复位，或者波特率不对")
    detail = "有 [boot] 行"
    m = re.search(r"SYSCLK=(\d+)", boot)
    if m:
        hz = int(m.group(1))
        detail += "，SYSCLK=%.0fMHz" % (hz / 1e6) if hz >= 1000000 else "，SYSCLK=%dHz" % hz
    m = re.search(r"UART=(\d+)", boot)
    if m:
        detail += "，UART=%s" % m.group(1)
    return ("启动日志", "正常", detail)


def _led_item(text):
    values = re.findall(r"led=(\d)", text)
    if len(set(values)) >= 2:
        return ("指示灯", "待看图确认", "日志里 led=1 和 led=0 在翻转，是否亮要看你拍的照片")
    if values:
        return ("指示灯", "待看图确认", "日志里 led 一直是 %s，没有翻转" % values[-1])
    return ("指示灯", "待看图确认", "日志里没有 led 状态，需要看照片确认")


def _screen_item(text):
    fills = re.findall(r"oled fill ret=(\d)", text)
    inits = re.findall(r"oled init ret=(\d)", text)
    value = fills[-1] if fills else (inits[-1] if inits else None)
    if value is None:
        return ("屏幕", "不确定", "日志里没有 oled 相关行，需要看照片确认")
    if value == "0":
        return ("屏幕", "待看图确认", "oled fill ret=0（HAL_OK），屏幕有没有显示要看你拍的照片")
    if value == "1":
        return ("屏幕", "异常", "oled ret=1（HAL_ERROR）：多半是从机地址不对或没有应答")
    if value == "3":
        return ("屏幕", "异常", "oled fill ret=3（HAL_TIMEOUT）：查 OLED 的 GND、SCL、SDA 有没有接好")
    return ("屏幕", "异常", "oled ret=%s，屏幕没有正常刷新" % value)


def _idle_seconds(info):
    """距离最后一次收到串口数据过了几秒；探针没报这一项时返回 None。"""
    value = info.get("idle_s") if isinstance(info, dict) else None
    return float(value) if isinstance(value, (int, float)) else None


def checkup(serial_text, serial_info=None, on_stage=None):
    """依次查串口、启动日志、指示灯、屏幕，返回本地证据。

    serial_text 要给完整缓冲：截断只发生在发给模型的那一段（见 diagnose）。
    serial_info 为 None 表示相机端没开串口采集；为 dict 表示开了（即使没读到东西）。
    灯和屏幕的“亮不亮”只能看图，所以状态是“待看图确认”，不替照片下结论。
    """
    text = serial_text or ""
    lines = since_last_boot(text)
    tail = "\n".join(lines)
    idle = _idle_seconds(serial_info)
    _stage(on_stage, CHECKUP_STAGES[0])
    serial = _serial_item(tail, serial_info)
    _stage(on_stage, CHECKUP_STAGES[1])
    boot = _boot_item(tail, [line.strip() for line in lines if line.strip()])
    if idle is not None and idle > SERIAL_STALE_S:
        # 缓冲停在几秒前：里面是旧内容，不能拿它说“现在正常”
        note = "已经 %d 秒没有新数据：缓冲里的内容是这之前的，板子现在的状态看不到" % idle
        if serial[1] == "正常":
            serial = (serial[0], "不确定", note)
        if boot[1] == "正常":
            boot = (boot[0], "不确定", note)
    _stage(on_stage, CHECKUP_STAGES[2])
    led = _led_item(tail)
    _stage(on_stage, CHECKUP_STAGES[3])
    screen = _screen_item(tail)
    items = [serial, boot, led, screen]
    evidence = "\n".join("- %s：%s，%s" % (name, state, detail) for name, state, detail in items)
    return Checkup(items=items, text=evidence, serial_chars=len(tail.strip()))


def has_problem(report):
    """体检里有没有“异常”项。

    只有“异常”才算：指示灯/屏幕的“待看图确认”是正常状态（本地判不了，等照片），
    不能因为这两项去复位板子。
    """
    if report is None:
        return False
    return any(state == "异常" for _name, state, _detail in report.items)


def diagnose(client, kb, question, jpeg=None, serial_text="", use_kb=True, history=(),
             model=None, max_tokens=600, serial_info=None, on_stage=None, before_text="",
             probe=None):
    """一次完整的诊断：问题 + 照片 +（可选）知识库/串口/探针 → Result。

    client 需要提供 complete(model, messages, max_tokens=..., images=[jpeg])。
    问题命中“整板体检”时改走体检提示词：本地先测四项，再由模型逐项给结论。
    before_text 是自动复位前那一轮的体检证据，让模型说“暂时正常，复位前出现过…”。
    probe 只在这次请求确实是「测串口」时才传：它是 summarize_probe() 的摘要，
    里面只有状态、数值和原因，没有原始位流——原样发给模型会让它去猜波形。
    """
    model = model or ans.MODEL
    started = time.monotonic()
    intent, info = router.classify(question)
    label = info["label"]
    snippets = []
    if use_kb and kb is not None and intent not in ("notes", "checkup"):
        snippets = kb.search(retrieval_query(question, label))
    use_image = bool(info.get("image")) and jpeg is not None
    serial = serial_excerpt(serial_text)
    probe_text = probe_mod.brief(probe) if probe else ""
    report = None
    if intent == "checkup":
        report = checkup(serial_text, serial_info, on_stage=on_stage)
        messages = ans.checkup_messages(question, report.text, has_image=use_image,
                                        before_text=before_text,
                                        still_bad=has_problem(report))
    else:
        messages = ans.build_messages(question, label, router.FOCUS.get(intent, ""), snippets,
                                     list(history), has_image=use_image, serial_text=serial,
                                     probe_text=probe_text)
    raw = client.complete(model, messages, max_tokens=max_tokens,
                          images=[jpeg] if use_image else None)
    elapsed = time.monotonic() - started
    return Result(answer=ans.parse(raw), intent=intent, intent_label=label, kb_snippets=snippets,
                  messages=messages, raw_response=(raw or "").strip(), model=model,
                  elapsed_s=elapsed, question=question, used_image=use_image,
                  serial_chars=len(serial), checkup=report, probe=probe or None)
