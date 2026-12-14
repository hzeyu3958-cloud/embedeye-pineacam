"""maix.pinmap 桩：记录引脚复用调用，测试可断言「配了哪些脚」。"""

CALLS = []           # [(pin, func)]
FAIL = {}            # {pin: 返回码}，用来模拟复用失败


def set_pin_function(pin, func):
    CALLS.append((pin, func))
    return FAIL.get(pin, 0)


def get_pins():
    return []


def get_pin_functions(pin):
    return []
