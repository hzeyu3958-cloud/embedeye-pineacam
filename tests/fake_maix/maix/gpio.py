"""maix.gpio 桩：记录引脚配置和电平变化，测试据此判断复位脉冲有没有发出去。"""

CALLS = []          # [("pin_function", pin, func), ("gpio", name, mode), ("value", name, 1)]


class Mode:
    IN = "IN"
    OUT = "OUT"


class GPIO:
    def __init__(self, name, mode=Mode.IN):
        self.name = name
        self.mode = mode
        self.level = None
        CALLS.append(("gpio", name, mode))

    def value(self, level=None):
        if level is None:
            return self.level if self.level is not None else 0
        self.level = level
        CALLS.append(("value", self.name, level))
        return level

    def high(self):
        return self.value(1)

    def low(self):
        return self.value(0)
