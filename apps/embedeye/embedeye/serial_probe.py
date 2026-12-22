"""串口采集：后台线程一直读目标板的调试串口，提问时取一份快照。

接线（只接两根线，IO 是 3.3V，禁止接 5V 信号）：
    目标板 TX  ->  相机 RX
    目标板 GND ->  相机 GND

MaixCAM2 的官方示例是 A21=UART4_TX、A22=UART4_RX、/dev/ttyS4；松果CAM 是否引出这两个脚
要在真机上核对（见 docs/wiring.md）。设备和引脚都可以从配置改。

波特率：默认 115200。收到的内容不可打印字符太多时，依次试 9600、19200、38400、57600、
115200，并记住实际采用的速率和“发生过自动切换”。开机时目标板可能还没打印，所以运行期间
也要判一次：新收到的内容全是乱码就重新走一遍阶梯；没有更好的就退回原速率继续听。
串口打不开时照常提问，只是拿不到串口内容。
"""
import logging
import threading
import time

log = logging.getLogger("embedeye.serial")

DEFAULT_DEVICE = "/dev/ttyS4"
DEFAULT_PINS = (("A21", "UART4_TX"), ("A22", "UART4_RX"))
DEFAULT_BAUD = 115200
BAUD_LADDER = (9600, 19200, 38400, 57600, 115200)
GOOD_QUALITY = 0.85            # 可打印字符占比达到这个值就算波特率对了
REDECODE_BYTES = 256           # 攒够这么多新字节才重新判一次波特率
RESELECT_GAP_S = 3.0           # 两次重新判定之间至少隔这么久，别来回折腾串口
KEEP_LINES = 200
KEEP_CHARS = 4096
BOOT_MARK = "[boot]"
BOOT_HEAD_CHARS = 2000         # 最近一次 [boot] 起另存开头这么多字符：缓冲滚掉后体检还要看初始化


def text_quality(data):
    """0~1：按 UTF-8 解码后可打印字符的比例。波特率不对时几乎全是替换符。"""
    if not data:
        return 0.0
    text = data.decode("utf-8", "replace")
    if not text:
        return 0.0
    bad = text.count("\ufffd") + sum(1 for ch in text if not (ch.isprintable() or ch in "\r\n\t"))
    return 1.0 - bad / len(text)


class SerialProbe:
    """持续读串口，保留最近 keep_lines 行 / keep_chars 字符。"""

    def __init__(self, device=DEFAULT_DEVICE, baud=DEFAULT_BAUD, pins=DEFAULT_PINS,
                 opener=None, auto_baud=True, keep_lines=KEEP_LINES, keep_chars=KEEP_CHARS,
                 window_s=2.0, min_bytes=64, read_interval=0.05,
                 redecode_bytes=REDECODE_BYTES, reselect_gap_s=RESELECT_GAP_S):
        self.device = device
        self.baud = int(baud)
        self.pins = [tuple(p) for p in (pins or ())]
        self.keep_lines, self.keep_chars = keep_lines, keep_chars
        self.window_s, self.min_bytes, self.read_interval = window_s, min_bytes, read_interval
        self.redecode_bytes, self.reselect_gap_s = redecode_bytes, reselect_gap_s
        self._opener = opener
        self._auto_baud = auto_baud
        self._configured_baud = int(baud)
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._recent = bytearray()          # 上次判定之后新收到的字节
        self._head = bytearray()            # 最近一次 [boot] 起的开头一段
        self._last_at = 0.0                 # 最后收到数据的时间（monotonic）
        self._last_reselect = 0.0
        self._port = None
        self._stop = threading.Event()
        self._bytes = 0
        self.switched = False
        self.ok = False
        self.error = ""
        self.thread = None

    # ------------------------------------------------------------ 生命周期
    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name="ee-serial", daemon=True)
            self.thread.start()
        return self

    def stop(self):
        self._stop.set()
        port, self._port = self._port, None
        self._close(port)

    def info(self):
        idle = time.monotonic() - self._last_at if self._last_at else None
        returning = {"ok": bool(self.ok), "baud": self.baud, "switched": bool(self.switched),
                     "device": self.device, "error": self.error, "bytes": self._bytes,
                     "idle_s": idle}
        return returning

    # ------------------------------------------------------------ 读取
    def snapshot(self):
        """串口快照：最近 200 行且不超过 4096 字符，没读到内容时返回空串。"""
        with self._lock:
            data = bytes(self._buf)
        text = data.decode("utf-8", "replace").replace("\x00", "")
        return "\n".join(text.splitlines()[-self.keep_lines:])[-self.keep_chars:]

    def full_snapshot(self):
        """体检用：完整缓冲，缓冲里已经没有 [boot] 时把另存的开头一段补在前面。

        板子跑久了启动日志会被挤出缓冲，体检却要看那一段（oled init 就在里面）。
        """
        with self._lock:
            data = bytes(self._buf)
            head = bytes(self._head)
        text = data.decode("utf-8", "replace").replace("\x00", "")
        if head and BOOT_MARK.encode() not in data:
            head_text = head.decode("utf-8", "replace").replace("\x00", "")
            text = head_text + "\n" + text if text else head_text
        return text

    def _track_head(self, data):
        """另存最近一次 [boot] 起的开头一段；新的 [boot] 一出现就从头再来。"""
        raw = bytes(self._head) + bytes(data)
        cut = raw.rfind(BOOT_MARK.encode())
        if cut >= 0:
            raw = raw[cut:]
        self._head = bytearray(raw[:BOOT_HEAD_CHARS])

    def _feed(self, data):
        with self._lock:
            self._buf += data
            self._recent += data
            limit = self.keep_chars * 4
            if len(self._buf) > limit:             # 只留够取快照的量，别撑大内存
                del self._buf[:-limit]
            if len(self._recent) > self.redecode_bytes * 4:
                del self._recent[:-self.redecode_bytes * 2]
            self._track_head(data)
            self._last_at = time.monotonic()
        self._bytes += len(data)
        self.ok = True

    # ------------------------------------------------------------ 内部
    def _open(self, rate):
        if self._opener is not None:
            return self._opener(self.device, rate)
        from maix import pinmap, uart
        for pin, func in self.pins:
            try:
                pinmap.set_pin_function(pin, func)
            except Exception as exc:
                log.warning("设置引脚 %s=%s 失败：%s", pin, func, exc)
        return uart.UART(self.device, rate)

    @staticmethod
    def _close(port):
        if port is None:
            return
        try:
            port.close()
        except Exception:
            pass

    def _read_window(self, port):
        """开机探一段数据，用来判断波特率。"""
        data, deadline = bytearray(), time.monotonic() + self.window_s
        while time.monotonic() < deadline and len(data) < self.min_bytes and not self._stop.is_set():
            chunk = self._read_once(port)
            if chunk:
                data += chunk
            else:
                time.sleep(self.read_interval)
        return bytes(data)

    def _read_once(self, port):
        try:
            chunk = port.read()
        except Exception as exc:
            raise OSError(f"读串口失败：{exc}") from exc
        return bytes(chunk) if chunk else b""

    def _run(self):
        try:
            if not self._select_port():
                return
        except Exception as exc:
            self.error = f"打不开串口 {self.device}：{str(exc)[:60]}"
            log.warning("%s", self.error)
            return
        while not self._stop.is_set():
            port = self._port
            if port is None:                       # 重新判定时已经关掉了串口，等下一轮
                break
            try:
                chunk = self._read_once(port)
            except OSError as exc:
                self.error = str(exc)[:80]
                log.warning("%s", self.error)
                break
            if chunk:
                self._feed(chunk)
                self._check_quality()
            else:
                time.sleep(self.read_interval)
        self._close(self._port)
        self._port = None

    def _check_quality(self):
        """新收到的内容全都不像正常文字时，重新判定波特率。

        开机那一刻目标板可能还没打印，速率就那么定下来了；等它真按 9600 发过来，
        115200 上收到的就永远是乱码，所以运行期间也得再判一次。
        """
        if not self._auto_baud:
            return
        if time.monotonic() - self._last_reselect < self.reselect_gap_s:
            return
        with self._lock:
            recent = bytes(self._recent)
        if len(recent) < self.redecode_bytes:
            return
        if text_quality(recent[-self.redecode_bytes:]) >= GOOD_QUALITY:
            with self._lock:
                self._recent = bytearray()
            return
        with self._lock:
            self._recent = bytearray()
        self._last_reselect = time.monotonic()
        self._reselect()

    def _reselect(self):
        """关掉当前串口，按阶梯重挑一次；都不行就退回原来的速率继续听。"""
        current = self.baud
        self._close(self._port)
        self._port = None
        for rate in (r for r in BAUD_LADDER if r != current):
            if self._stop.is_set():
                return
            try:
                port = self._open(rate)
            except Exception as exc:
                log.warning("重新判定时打不开 %d：%s", rate, exc)
                continue
            data = self._read_window(port)
            if data and text_quality(data) >= GOOD_QUALITY:
                with self._lock:                   # 旧速率的字节是乱码，留着只会污染快照
                    self._buf.clear()
                    self._recent = bytearray()
                    self._head = bytearray()
                self._port, self.baud = port, rate
                self.switched = rate != self._configured_baud
                self.error = ""
                self._feed(data)
                log.warning("串口波特率重新判定：%d -> %d", current, rate)
                return
            self._close(port)
        self._port = self._open(current)
        self.baud = current
        self.error = "串口内容不像正常文字（波特率可能不对）"
        log.warning("%s：继续用 %d 读", self.error, current)

    def _select_port(self):
        """按 115200 → 9600… 的顺序挑一个能读出文字的波特率；都读不出就先用配置的。"""
        candidates = [self._configured_baud]
        if self._auto_baud:
            candidates += [rate for rate in BAUD_LADDER if rate != self._configured_baud]
        best = None
        for rate in candidates:
            port = self._open(rate)
            data = self._read_window(port)
            if not data:                            # 没数据：多半只是还没打印，继续用这个速率听
                self._port, self.baud = port, rate
                return True
            quality = text_quality(data)
            if quality >= GOOD_QUALITY:
                self._port, self.baud = port, rate
                self.switched = rate != self._configured_baud
                if self.switched:
                    log.warning("串口波特率自动切换：%d -> %d", self._configured_baud, rate)
                self._feed(data)
                return True
            self._close(port)
            if best is None or quality > best[0]:
                best = (quality, rate)
            if self._stop.is_set():
                return False
        if best is not None:                        # 都不像正常文字：用最像的那个，照样记录
            port = self._open(best[1])
            self._port, self.baud = port, best[1]
            self.switched = best[1] != self._configured_baud
            self.error = "串口内容不像正常文字（波特率可能不对）"
            log.warning("%s：用 %d 继续读", self.error, best[1])
            return True
        return False
