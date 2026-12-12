"""maix.image 桩：画布只记尺寸，不做真实绘制。"""


class Color:
    def __init__(self, r=0, g=0, b=0):
        self.rgb = (r, g, b)

    @staticmethod
    def from_rgb(r, g, b):
        return Color(r, g, b)

    def __eq__(self, other):
        return isinstance(other, Color) and other.rgb == self.rgb

    def __repr__(self):
        return f"Color{self.rgb}"


class Size:
    def __init__(self, w, h):
        self._w, self._h = int(w), int(h)

    def width(self):
        return self._w

    def height(self):
        return self._h


class Image:
    def __init__(self, w=1, h=1, bg=None):
        self._w, self._h = int(w), int(h)
        self.bg = bg
        self.calls = []              # 绘制调用记录，测试断言用

    def width(self):
        return self._w

    def height(self):
        return self._h

    def draw_rect(self, *args, **kwargs):
        self.calls.append(("rect", args))

    def draw_string(self, *args, **kwargs):
        self.calls.append(("string", args))

    def draw_image(self, *args, **kwargs):
        self.calls.append(("image", args))

    def resize(self, w, h):
        return Image(w, h, self.bg)

    def copy(self):
        return Image(self._w, self._h, self.bg)

    def to_jpeg(self, quality=90):
        return Jpeg(b"\xff\xd8" + b"\x00" * 8 + b"\xff\xd9")


class Jpeg:
    def __init__(self, data):
        self._data = data

    def to_bytes(self):
        return self._data


FONTS = {}


def load_font(name, path, size=22):
    FONTS[name] = (path, size)


def set_default_font(name):
    FONTS["__default__"] = name


def string_size(s, scale=1.0):
    return Size(len(str(s)) * 11 * scale, 22 * scale)
