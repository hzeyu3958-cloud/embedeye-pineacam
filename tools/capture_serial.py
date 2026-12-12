"""按固定波特率原样抓一段串口，存成用例的 serial.txt。

为什么不直接用应用里的串口快照：应用会自动试速率。F01 的故障就是“板子按 9600 发、
接收端按 115200 收”，自动切换会把它悄悄修好，C 组拿到正常文字，这个用例就白做了。
所以采集必须关掉自动切换，本脚本只按 --baud 读一个速率，一个字节都不改。

在板子上跑（不是电脑）：

    python capture_serial.py --seconds 8 --out serial.txt
    python capture_serial.py --baud 9600 --seconds 8 --out /tmp/s.txt

抓完把文件拷进 testcases/<编号>/serial.txt。解码规则和应用一致：UTF-8 尽力解码，
解不出来的字节留替换符（乱码原样保留，不许补造、不许手动修）。
"""
import argparse
import sys
import time

DEFAULT_DEVICE = "/dev/ttyS4"
DEFAULT_BAUD = 115200
DEFAULT_PINS = (("A21", "UART4_TX"), ("A22", "UART4_RX"))
MAX_BYTES = 64 * 1024


def read_once(port):
    try:
        chunk = port.read()
    except Exception as exc:
        raise OSError("读串口失败：%s" % exc) from exc
    return bytes(chunk) if chunk else b""


def capture(port, seconds, limit=MAX_BYTES, interval=0.05):
    """按原样收 seconds 秒（最多 limit 字节），返回原始字节。"""
    data = bytearray()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and len(data) < limit:
        chunk = read_once(port)
        if chunk:
            data += chunk
        else:
            time.sleep(interval)
    return bytes(data)


def as_text(data):
    """和应用一致的解码：能解的照写，解不了留替换符，乱码不许洗掉。"""
    return data.decode("utf-8", "replace").replace("\x00", "")


def open_port(device, baud, pins):
    from maix import pinmap, uart
    for pin, func in pins:
        try:
            pinmap.set_pin_function(pin, func)
        except Exception as exc:
            print("设置引脚 %s=%s 失败：%s" % (pin, func, exc), file=sys.stderr)
    return uart.UART(device, baud)


def parse_pins(text):
    pairs = []
    for chunk in (text or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        pin, _, func = chunk.partition("=")
        pairs.append((pin.strip(), func.strip()))
    return pairs


def main(argv=None):
    ap = argparse.ArgumentParser(description="按固定波特率原样抓串口（不做自动切换）")
    ap.add_argument("--device", default=DEFAULT_DEVICE)
    ap.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--pins", default=",".join("%s=%s" % p for p in DEFAULT_PINS))
    ap.add_argument("--out", default="", help="写进这个文件；不给就打到标准输出")
    args = ap.parse_args(argv)

    port = open_port(args.device, args.baud, parse_pins(args.pins))
    try:
        data = capture(port, args.seconds)
    finally:
        try:
            port.close()
        except Exception:
            pass

    text = as_text(data)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        print("%d 字节（%d 字符）-> %s" % (len(data), len(text), args.out), file=sys.stderr)
    else:
        sys.stdout.write(text)
        print("\n%d 字节（%d 字符），按 %d 原样读出" % (len(data), len(text), args.baud),
              file=sys.stderr)
    return 0 if data else 1


if __name__ == "__main__":
    sys.exit(main())
