"""主动发现：不等用户提问，盯着串口最后一段，发现异常就在预览页提示一句。

演示价值：板子进了 HardFault、栈溢出、断言失败时，屏幕上会自己冒出一行提示，而不是等
用户说“帮我看看”。提示只说**看到的现象**（串口里出现了哪一行），不说根因，也不提故障编号。

只扫最后一个 `[boot]` 之后的内容：复位恢复正常之后，旧日志里的 HardFault 不能再冒出来。
"""
import logging
import time

from . import pipeline

log = logging.getLogger("embedeye")

COOLDOWN_S = 60.0              # 同一条线索最多每这么久提醒一次，别在预览页刷屏
GARBLED_RATIO = 0.1            # 和 pipeline 一致：替换符超过这个比例就当乱码

# 按严重程度排；先命中的先报
SIGNATURES = (
    ("[fault] HardFault", "串口里出现 HardFault，目标板可能停住了"),
    ("[fatal] assert failed", "串口里出现断言失败，目标板停住了"),
    ("[rtos] task overflow", "串口里出现 task overflow，任务栈不够用"),
    ("[fault] Error_Handler", "串口里出现 Error_Handler，目标板卡在初始化"),
)


def _oled_error(lines):
    """日志里最后一次 oled 返回值；非 0 说明屏幕没起来。"""
    value = None
    for line in lines:
        if "oled" in line and "ret=" in line:
            try:
                value = line.rsplit("ret=", 1)[1].strip().split()[0]
            except IndexError:
                continue
    return value


def scan(text):
    """看一段串口内容，返回要提示的一句话；没有问题返回空串。"""
    lines = pipeline.since_last_boot(text or "")
    tail = "\n".join(lines)
    for needle, message in SIGNATURES:
        if needle in tail:
            return message
    stripped = tail.strip()
    if stripped and stripped.count("\ufffd") / len(stripped) > GARBLED_RATIO:
        return "串口收到的内容像乱码，波特率可能不对"
    ret = _oled_error(lines)
    if ret not in (None, "0"):
        return "OLED 返回 ret=%s，屏幕可能没有亮" % ret
    return ""


class Watcher:
    """把 scan 的结果去重：同一条线索在 cooldown 内只报一次。"""

    def __init__(self, cooldown=COOLDOWN_S, clock=None):
        self.cooldown = float(cooldown)
        self.clock = clock or time.monotonic
        self.last = ""
        self.last_at = 0.0

    def check(self, text):
        message = scan(text)
        if not message:
            return ""
        now = self.clock()
        if message == self.last and now - self.last_at < self.cooldown:
            return ""
        self.last, self.last_at = message, now
        return message

    def reset(self):
        self.last, self.last_at = "", 0.0
