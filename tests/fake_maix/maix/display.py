"""maix.display 桩：480x640 竖屏，show() 只记下最后一帧。"""
import os


class Display:
    def __init__(self):
        size = os.environ.get("PINEACAM_FAKE_SCREEN", "480x640")
        w, h = (int(v) for v in size.split("x"))
        self._w, self._h = w, h
        self.shown = None

    def width(self):
        return self._w

    def height(self):
        return self._h

    def show(self, img):
        self.shown = img

    def close(self):
        pass
