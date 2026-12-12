"""maix.touchscreen 桩：默认没人按屏幕，测试可以塞入点击队列。"""


class TouchScreen:
    def __init__(self):
        self.presses = []            # [(x, y, pressed)]

    def read(self):
        if self.presses:
            return self.presses.pop(0)
        return 0, 0, False

    def close(self):
        pass
