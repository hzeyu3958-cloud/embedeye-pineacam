"""松果CAM 硬件自检：不联网，逐项验证 App 依赖的板端 API。

用法（在板子上）：python3 /root/pineacam_dev/hwtest.py
每一项独立 try/except，一项失败不影响后面的项。
"""
import os
import subprocess
import sys
import time
import traceback

RESULTS = []


def check(name):
    def deco(fn):
        try:
            info = fn()
            RESULTS.append((name, True, info))
            print(f"[PASS] {name}: {info}", flush=True)
        except Exception as exc:
            RESULTS.append((name, False, f"{type(exc).__name__}: {exc}"))
            print(f"[FAIL] {name}: {type(exc).__name__}: {exc}", flush=True)
            traceback.print_exc()
        return fn
    return deco


@check("python")
def _py():
    return f"{sys.version.split()[0]} pid={os.getpid()}"


@check("maix import")
def _maix():
    import maix
    return f"maix {getattr(maix, '__version__', '?')}"


@check("display")
def _display():
    global disp, W, H
    from maix import display
    disp = display.Display()
    W, H = disp.width(), disp.height()
    return f"{W}x{H}"


@check("font + draw")
def _font():
    from maix import image
    FONT = "/maixapp/share/font/SourceHanSansCN-Regular.otf"
    image.load_font("zh", FONT, size=22)
    image.set_default_font("zh")
    img = image.Image(W, H, image.Format.FMT_RGB888, bg=image.Color.from_rgb(13, 18, 29))
    fg = image.Color.from_rgb(244, 249, 255)
    img.draw_rect(20, 20, W - 40, 60, image.Color.from_rgb(41, 174, 152), 2)
    img.draw_string(30, 34, "松果之眼 自检 zh OK", fg, scale=1.0)
    size = image.string_size("松果之眼自检", scale=1.0)
    return f"string_size width={size.width()} height={size.height()}"


@check("camera open/read/jpeg/close x3")
def _camera():
    from maix import camera
    sizes = []
    for i in range(3):
        cam = camera.Camera(640, 480)
        img = None
        t0 = time.monotonic()
        while time.monotonic() - t0 < 1.3:          # AE 收敛
            img = cam.read()
            time.sleep(0.03)
        jpeg = img.to_jpeg(90).to_bytes()
        cam.close()
        del cam
        time.sleep(0.3)
        sizes.append((len(jpeg), jpeg[:2] == b"\xff\xd8", jpeg[-2:] == b"\xff\xd9"))
    return sizes


@check("draw_image scaled + show")
def _show():
    from maix import camera, image
    cam = camera.Camera(640, 480)
    try:
        frame = cam.read()
        canvas = image.Image(W, H, image.Format.FMT_RGB888, bg=image.COLOR_BLACK)
        canvas.draw_image(frame, 0, 0, W, H - 64)
        canvas.draw_string(12, H - 50, "预览成功 2 秒后关闭", image.COLOR_WHITE, scale=1.0)
        disp.show(canvas)
        time.sleep(2)
    finally:
        cam.close()
    return f"frame {frame.width()}x{frame.height()} -> {W}x{H - 64}"


@check("touch read (2s)")
def _touch():
    from maix import touchscreen
    ts = touchscreen.TouchScreen()
    events, t0 = 0, time.monotonic()
    while time.monotonic() - t0 < 2:
        x, y, pressed = ts.read()
        if pressed:
            events += 1
        time.sleep(0.02)
    ts.close()
    return f"pressed samples={events}"


@check("aplay beep 24k")
def _aplay():
    import math
    import struct
    rate = 24000
    samples = b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 660 * i / rate)))
                       for i in range(rate // 2))
    p = subprocess.run(["aplay", "-q", "-D", "plughw:0,1", "-r", str(rate), "-f", "S16_LE", "-c", "1"],
                       input=samples, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    return f"rc={p.returncode} stderr={p.stderr.decode(errors='replace').strip()[:120]!r}"


@check("aplay wav file")
def _aplay_wav():
    import wave
    path = "/tmp/pineacam_hwtest.wav"
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\x00\x00" * 2400)                 # 50 ms 静音，只验证链路
    p = subprocess.run(["aplay", "-q", "-D", "plughw:0,1", path],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    return f"rc={p.returncode} stderr={p.stderr.decode(errors='replace').strip()[:120]!r}"


@check("libs")
def _libs():
    import importlib
    out = []
    for m in ("requests", "websockets", "numpy"):
        mod = importlib.import_module(m)
        out.append(f"{m}={getattr(mod, '__version__', '?')}")
    return " ".join(out)


@check("memory")
def _mem():
    with open("/proc/meminfo") as f:
        info = dict(line.split(":", 1) for line in f if ":" in line)
    return f"MemAvailable={info['MemAvailable'].strip()}"


@check("dns / internet")
def _net():
    import socket
    socket.setdefaulttimeout(4)
    socket.getaddrinfo("api.modelbest.cn", 443)
    return "resolvable"


def _cleanup():
    try:
        disp.close()
    except Exception:
        pass


_cleanup()
failed = [r for r in RESULTS if not r[1]]
print(f"\n==== {len(RESULTS) - len(failed)}/{len(RESULTS)} passed ====", flush=True)
for name, ok, info in failed:
    print(f"  FAILED {name}: {info}", flush=True)
