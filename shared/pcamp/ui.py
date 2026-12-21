"""屏幕与触摸：480x640 竖屏。参数顺序按 MaixPy 4.12.6 真机：draw_image(x, y, img)。

所有坐标都按 self.w / self.h 计算，换屏幕分辨率不用改代码。
"""
import logging
import os

from maix import display, image, touchscreen

FONT_PATH = os.environ.get("PINEACAM_FONT", "/maixapp/share/font/SourceHanSansCN-Regular.otf")

BG = (13, 18, 29)
FG = (244, 249, 255)
ACCENT = (41, 174, 152)
MUTED = (55, 66, 78)
RED = (195, 72, 80)
AMBER = (214, 158, 66)


def rgb(t):
    return image.Color.from_rgb(*t)


class Button:
    def __init__(self, bid, x, y, w, h, label):
        self.id, self.x, self.y, self.w, self.h, self.label = bid, x, y, w, h, label

    def hit(self, x, y):
        return self.x <= x <= self.x + self.w and self.y <= y <= self.y + self.h


class Ui:
    BAR_H = 84

    def __init__(self):
        image.load_font("zh", FONT_PATH, size=22)
        image.set_default_font("zh")
        self.screen = display.Display()
        self.touch = touchscreen.TouchScreen()
        self.w, self.h = self.screen.width(), self.screen.height()
        self.canvas = image.Image(self.w, self.h, bg=rgb(BG))
        self._down = None
        self._last_down = None
        self._wrap_cache = {}
        self.btn_main = Button("main", 16, self.h - self.BAR_H + 12, self.w - 16 - 150, 60, "拍一张")
        self.btn_exit = Button("exit", self.w - 134, self.h - self.BAR_H + 12, 118, 60, "退出")
        self.buttons = [self.btn_main, self.btn_exit]

    # ---------------------------------------------------------------- 绘制
    def clear(self, color=BG):
        self.canvas.draw_rect(0, 0, self.w, self.h, rgb(color), thickness=-1)

    def text(self, x, y, s, color=FG, scale=1.0):
        self.canvas.draw_string(int(x), int(y), s, rgb(color), scale=scale)

    def text_width(self, s, scale=1.0):
        try:
            return image.string_size(s, scale=scale).width()
        except Exception:
            return int(len(s) * 22 * scale)

    def wrap(self, s, max_w, scale=1.0):
        """按像素宽度折行：逐字累加，中西文都适用。结果带缓存（每帧都会重画同一段文字）。"""
        key = (s, max_w, scale)
        if key in self._wrap_cache:
            return self._wrap_cache[key]
        lines, cur = [], ""
        for para in (s or "").split("\n"):
            cur = ""
            for ch in para:
                if self.text_width(cur + ch, scale) > max_w and cur:
                    lines.append(cur)
                    cur = ch
                else:
                    cur += ch
            lines.append(cur)
        if len(self._wrap_cache) >= 256:     # 键是整段文字，每次新回答/新笔记都是新键，不封顶会一直涨
            self._wrap_cache.clear()
        self._wrap_cache[key] = lines
        return lines

    def paragraph(self, x, y, w, s, color=FG, scale=0.85, line_gap=6, max_lines=None):
        """画一段自动折行的文字，返回下一行的 y。超出的部分以 … 结尾。"""
        lines = self.wrap(s, w, scale)
        line_h = int(22 * scale) + line_gap
        if max_lines is not None and len(lines) > max_lines:
            lines = lines[:max_lines]
            last = lines[-1]
            while last and self.text_width(last + "…", scale) > w:
                last = last[:-1]
            lines[-1] = last + "…"
        for line in lines:
            self.text(x, y, line, color, scale)
            y += line_h
        return y

    def centered(self, y, s, color=FG, scale=1.0):
        self.text(max(8, (self.w - self.text_width(s, scale)) // 2), y, s, color, scale)

    def image_fit(self, img, x, y, w, h):
        """等比缩放并居中画进 (x, y, w, h) 区域。"""
        iw, ih = img.width(), img.height()
        s = min(w / iw, h / ih)
        dw, dh = max(1, int(iw * s)), max(1, int(ih * s))
        try:
            small = img.resize(dw, dh)
        except Exception:
            small = img
        self.canvas.draw_rect(x, y, w, h, rgb((0, 0, 0)), thickness=-1)
        self.canvas.draw_image(x + (w - small.width()) // 2, y + (h - small.height()) // 2, small)

    def button(self, btn, label=None, color=ACCENT):
        self.canvas.draw_rect(btn.x, btn.y, btn.w, btn.h, rgb(color), thickness=-1)
        s = label or btn.label
        self.text(btn.x + (btn.w - self.text_width(s, 1.0)) // 2,
                  btn.y + (btn.h - 22) // 2, s, FG, 1.0)

    def bar(self, main_label, main_color=ACCENT):
        self.canvas.draw_rect(0, self.h - self.BAR_H, self.w, self.BAR_H, rgb(BG), thickness=-1)
        self.button(self.btn_main, main_label, main_color)
        self.button(self.btn_exit, color=MUTED)

    def show(self):
        self.screen.show(self.canvas)

    # ---------------------------------------------------------------- 触摸
    def poll(self):
        """按下再松开算一次点击；返回被点中的按钮 id，没有则 None。"""
        try:
            x, y, pressed = self.touch.read()
        except Exception:
            return None
        if pressed:
            self._down = (x, y)
            if self._down != self._last_down:
                logging.getLogger("pcamp.ui").info("触摸按下 raw=(%s, %s) 屏幕=%dx%d", x, y, self.w, self.h)
            self._last_down = (x, y)
            return None
        if self._down is None:
            return None
        up, self._down = self._down, None
        self._last_down = None
        logging.getLogger("pcamp.ui").info("触摸松开 up=%s raw=(%s, %s)", up, x, y)
        if (x, y) == (0, 0) or (x, y) == (-1, -1):
            x, y = up                      # 有的固件松开时坐标归零：用按下时的坐标
        for b in self.buttons:
            if b.hit(*up) and b.hit(x, y):
                return b.id
        return None

    def close(self):
        for closer in (self.touch, self.screen):
            try:
                closer.close()
            except Exception:
                pass
