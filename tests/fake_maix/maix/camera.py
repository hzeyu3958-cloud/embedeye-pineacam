"""maix.camera 桩：默认不出帧；测试可以设置 FRAME 或 OPEN_ERRORS。"""
from maix import image

FRAME = None          # 设置成 image.Image 时每帧返回它
OPEN_ERRORS = 0       # 前 N 次 Camera() 抛异常，用来模拟打不开


class Camera:
    def __init__(self, w=640, h=480):
        global OPEN_ERRORS
        if OPEN_ERRORS > 0:
            OPEN_ERRORS -= 1
            raise OSError("fake camera unavailable")
        self.w, self.h = w, h
        self.closed = False

    def read(self, block=True):
        return FRAME

    def close(self):
        self.closed = True
