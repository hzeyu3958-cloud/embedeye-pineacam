"""探针的采集适配层：真机 SPI2、假设备、采集会话、校准文件。

分工
  - `probe.py` 只管算，不碰硬件；
  - 这里只管「把字节采回来」和「校准是否可信」，解码全部交给 probe.py；
  - 界面、命令行和测试都通过 `ProbeRunner.measure()` 走同一条路径。

几条硬约束（写死在代码里，避免以后被顺手改掉）
  - 默认关闭：没配 `ee_probe_enabled` 时 `ProbeRunner.from_config` 不起设备、不读校准文件；
  - 真机只在 `RealSpi.open()` 里延迟 import maix，电脑上跑测试不会摸到硬件；
  - 一次只允许一个采集会话（模块级互斥），拿到锁才动设备，异常/取消都释放；
  - 应用侧总预算 5 s，另有块数和字节上限：不常驻录制、不跨块拼帧；
  - 合成（synthetic）校准永远不能签发给真机用。
"""
import hashlib
import json
import logging
import os
import threading
import time

from . import probe

log = logging.getLogger("embedeye.probe_hw")

CALIBRATION_FORMAT = 1
BLOCK_BYTES = 4096                    # 1 MS/s 下约 32.8 ms，够 9600 的 30 帧
SAFE_BLOCK_BYTES = 4096               # 实测上限：8192 会崩，非 4 倍数（>50）也会崩
MAX_BLOCKS = 4
BUDGET_S = 5.0                        # 一次请求最多采这么久，可取消
SPI_ID = 2
SPI_FREQ_HZ = 1_000_000
SPI_MODE = 0
SPI_BITS = 8
SPI_PINS = (("B18", "SPI2_MOSI"), ("B19", "SPI2_MISO"),
            ("B20", "SPI2_SCK"), ("B21", "SPI2_CS1"))
WIRING_HINT = ("测串口接线：目标板 PA9 经 1 kΩ → 相机 B19；两边共地、各自供电、只用 3.3 V。"
               "B18/B20/B21 是相机自己输出的脚，不要接目标板的输出。")

_SESSION_LOCK = threading.Lock()


class ProbeError(RuntimeError):
    """带机器可读原因的探针错误。"""

    def __init__(self, reason, message=""):
        super().__init__(message or probe.reason_text(reason))
        self.reason = reason
        self.message = message or probe.reason_text(reason)


def now_ns():
    """单调时钟纳秒。优先 clock_gettime_ns，退化到 monotonic()。"""
    getter = getattr(time, "clock_gettime_ns", None)
    if getter is not None:
        try:
            return int(getter(time.CLOCK_MONOTONIC))
        except (AttributeError, OSError, ValueError):
            pass
    return int(time.monotonic() * 1e9)


# ---------------------------------------------------------------- 校准
def calibration_template(measured_hz, requested_hz=SPI_FREQ_HZ, block_bytes=BLOCK_BYTES,
                         calibration_id="", source="hardware", board="", software="",
                         pin="B19", evidence="", note=""):
    """新建一份校准快照；字段顺序就是记录里的顺序，别随便改名（回放要靠它）。"""
    return {
        "format": CALIBRATION_FORMAT,
        "id": calibration_id or ("spi2-%dk-%s" % (round(measured_hz / 1000.0),
                                                 time.strftime("%Y%m%d"))),
        "source": source,
        "board": board,
        "software": software,
        "pin": pin,
        "spi_id": SPI_ID,
        "mode": SPI_MODE,
        "bits": SPI_BITS,
        "spi_bit_order": probe.SPI_BIT_ORDER,
        "uart_data_order": probe.UART_DATA_ORDER,
        "block_bytes": int(block_bytes),
        "requested_hz": float(requested_hz),
        "measured_hz": float(measured_hz),
        "verified": bool(source == "hardware"),
        "time_order_verified": bool(source == "hardware"),
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "evidence": evidence,
        "note": note,
    }


def load_calibration(path):
    """读校准文件；没有文件就报 calibration_missing，绝不用默认值凑一份。"""
    if not path:
        raise ProbeError("calibration_missing", "没有配置校准文件（ee_probe_calibration）")
    if not os.path.isfile(path):
        raise ProbeError("calibration_missing", "校准文件不存在：%s" % path)
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise ProbeError("calibration_invalid", "校准文件读不出来：%s" % exc)
    status, reason, message = probe.calibration_status(data)
    if status != "ok":
        raise ProbeError(reason, message)
    return data


def save_calibration(path, calibration):
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(calibration, handle, ensure_ascii=False, indent=2)
    return path


def verify_calibration(calibration, board="", software="", require_hardware=True):
    """应用侧入口：必须是已核验、且和当前板卡/软件对得上的硬件校准。"""
    status, reason, message = probe.calibration_status(calibration)
    if status != "ok":
        raise ProbeError(reason, message)
    if require_hardware:
        # 两种能签花的来源：独立仪器实测 SCK，或 F103 晶振驱动的已知方波（逐周期等长已核验）
        if calibration.get("source") not in ("hardware", "known_square"):
            raise ProbeError("calibration_synthetic", "模拟校准不能用于真机测量")
        if not calibration.get("verified"):
            raise ProbeError("calibration_unverified", "校准未核验：缺独立时基或参考方波证据")
        if not calibration.get("time_order_verified"):
            raise ProbeError("calibration_time_order", "校准没有核对外部时间顺序")
    for key, value, reason in (("board", board, "calibration_board"),
                               ("software", software, "calibration_software")):
        expected = (calibration.get(key) or "").strip()
        if value and expected and expected != value.strip():
            raise ProbeError(reason, "校准是为 %s=%s 做的，和当前 %s 不一致"
                             % (key, expected, value))
    return calibration


# ---------------------------------------------------------------- 设备
def unsafe_block_bytes(length):
    """这块板子上哪些长度会让内核崩（None=安全）；2026-12-14 实测结论。"""
    size = int(length)
    if size > SAFE_BLOCK_BYTES:
        return ("%d B 超过已验证上限 %d B：8192 B 会让板子直接崩溃重启"
                % (size, SAFE_BLOCK_BYTES))
    if size > 50 and size % 4:
        return ("%d B 大于 50 且不是 4 的倍数：51/54 B 会让板子直接崩溃重启" % size)
    return None


class RealSpi:
    """真机 SPI2：主机、模式 0、8 位、等长全双工，每块一次 write_read。"""

    def __init__(self, spi_id=SPI_ID, freq=SPI_FREQ_HZ, pins=SPI_PINS,
                 block_bytes=BLOCK_BYTES, allow_unsafe=False):
        self.spi_id = int(spi_id)
        self.freq = int(freq)
        self.pins = [tuple(pin) for pin in (pins or ())]
        self.block_bytes = int(block_bytes)
        self.allow_unsafe = bool(allow_unsafe)
        self.dev = None
        self.tx = b""

    def open(self):
        from maix import pinmap, spi            # 只有真机才走到这里
        danger = unsafe_block_bytes(self.block_bytes)
        if danger and not self.allow_unsafe:
            # 真机实测：51/54/8192 会把内核打挂。默认直接拒绝，只有 bench --allow-unsafe 才放行。
            raise ProbeError("unsafe_block_length", danger)
        if danger:
            log.warning("已跳过长度安全检查：%s", danger)
        for pin, func in self.pins:
            try:
                code = pinmap.set_pin_function(pin, func)
            except Exception as exc:
                raise ProbeError("pinmap", "引脚 %s 复用成 %s 失败：%s" % (pin, func, exc))
            if code not in (0, None):
                raise ProbeError("pinmap", "引脚 %s 复用成 %s 失败（返回 %s）" % (pin, func, code))
        try:
            dev = spi.SPI(self.spi_id, spi.Mode.MASTER, self.freq,
                          SPI_MODE, SPI_MODE, SPI_BITS, -1)
        except Exception as exc:
            raise ProbeError("busy", "打不开 SPI%d：%s" % (self.spi_id, exc))
        self.dev, self.tx = dev, bytes(self.block_bytes)   # 发送缓冲预分配，别在采集里分配
        return self

    def write_read(self, tx, length):
        if self.dev is None:
            raise ProbeError("device_error", "SPI 设备没打开")
        return self.dev.write_read(tx, length)

    def close(self):
        dev, self.dev = self.dev, None
        if dev is None:
            return
        closer = getattr(dev, "close", None)      # 4.12.6 的 SPI 没有 close()，只能丢引用
        if closer is None:
            log.debug("这块镜像的 SPI 没有 close()，直接丢掉引用")
            return
        try:
            closer()
        except Exception as exc:
            log.warning("关闭 SPI 异常: %s", exc)


class FakeDevice:
    """假设备：喂预先备好的块，能模拟无信号、短读、延迟和异常。

    只给测试和 `simulate` 用。真机出错绝不会自动降级成它——宁可不报数。
    """

    def __init__(self, blocks=(), delay_s=0.0, fail_at=None, short_at=None,
                 short_bytes=0, clock=time.monotonic, on_call=None):
        self.blocks = list(blocks)
        self.delay_s = float(delay_s)
        self.fail_at = fail_at
        self.short_at = short_at
        self.short_bytes = int(short_bytes)
        self.clock = clock
        self.on_call = on_call
        self.calls = []
        self.closed = False
        self.opened = False

    def open(self):
        self.opened = True
        return self

    def write_read(self, tx, length):
        index = len(self.calls)
        self.calls.append(int(length))
        if self.on_call is not None:
            self.on_call(index)
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.fail_at is not None and index == self.fail_at:
            raise ProbeError("device_error", "模拟设备在第 %d 次读的时候出错" % (index + 1))
        if not self.blocks:
            return b""
        # 目标板会一直发，假设备就循环供块（够采几块用）；按请求长度返回，像真机一样
        raw = bytes(self.blocks[index % len(self.blocks)].get("raw") or b"")
        if self.short_at is not None and index == self.short_at:
            return raw[:max(0, self.short_bytes)]
        return raw[:int(length)]

    def close(self):
        self.closed = True


# ---------------------------------------------------------------- 采集会话
class CaptureSession:
    """一次请求的采集：互斥、限块、限时、可取消，异常也把设备关掉。"""

    def __init__(self, device, block_bytes=BLOCK_BYTES, max_blocks=MAX_BLOCKS,
                 budget_s=BUDGET_S, cancel=None, clock=time.monotonic, on_stage=None,
                 stamp=None):
        self.device = device
        self.block_bytes = int(block_bytes)
        self.max_blocks = int(max_blocks)
        self.budget_s = float(budget_s)
        self.cancel = cancel
        self.clock = clock
        self.on_stage = on_stage
        self.stamp = stamp or now_ns

    def _stage(self, text):
        if self.on_stage is None:
            return
        try:
            self.on_stage(text)
        except Exception:
            pass

    def _cancelled(self):
        return self.cancel is not None and bool(getattr(self.cancel, "is_set", lambda: False)())

    def run(self):
        if not _SESSION_LOCK.acquire(blocking=False):
            return {"status": "error", "reason": "busy", "message": probe.reason_text("busy"),
                    "blocks": [], "elapsed_s": 0.0, "block_bytes": self.block_bytes,
                    "transfers": 0, "errors": 1}
        started = self.clock()
        blocks, status, reason = [], "ok", ""
        sessions = 0
        try:
            try:
                if getattr(self.device, "open", None):
                    self.device.open()
            except ProbeError as exc:
                return {"status": "error", "reason": exc.reason, "message": exc.message,
                        "blocks": [], "elapsed_s": 0.0, "block_bytes": self.block_bytes,
                        "transfers": 0, "errors": 1}
            except Exception as exc:
                return {"status": "error", "reason": "device_error", "message": str(exc)[:120],
                        "blocks": [], "elapsed_s": 0.0, "block_bytes": self.block_bytes,
                        "transfers": 0, "errors": 1}
            tx = bytes(self.block_bytes)
            for index in range(self.max_blocks):
                if self._cancelled():
                    status, reason = "cancelled", "cancelled"
                    break
                if self.clock() - started > self.budget_s:
                    status, reason = "timeout", "timeout"
                    break
                self._stage("采集中…第 %d 块" % (index + 1))
                begin = self.stamp()
                try:
                    raw = self.device.write_read(tx, len(tx))
                except ProbeError as exc:
                    blocks.append({"index": index + 1, "raw": b"", "expected_len": len(tx),
                                   "got_len": 0, "started_ns": begin, "ended_ns": self.stamp(),
                                   "error": exc.reason})
                    status, reason = "error", exc.reason
                    break
                except Exception as exc:
                    log.warning("采集出错: %s", exc)
                    blocks.append({"index": index + 1, "raw": b"", "expected_len": len(tx),
                                   "got_len": 0, "started_ns": begin, "ended_ns": self.stamp(),
                                   "error": "device_error"})
                    status, reason = "error", "device_error"
                    break
                end = self.stamp()
                sessions += 1
                raw = bytes(raw or b"")
                error = ""
                if len(raw) != len(tx):
                    error = "short_read"
                blocks.append({"index": index + 1, "raw": raw, "expected_len": len(tx),
                               "got_len": len(raw), "started_ns": begin, "ended_ns": end,
                               "error": error})
                if error:
                    status, reason = "error", "short_read"
                    break
            return {"status": status, "reason": reason,
                    "message": probe.reason_text(reason) if reason else "",
                    "blocks": blocks, "elapsed_s": round(self.clock() - started, 4),
                    "block_bytes": self.block_bytes, "transfers": sessions,
                    "errors": sum(1 for block in blocks if block["error"])}
        finally:
            try:
                if getattr(self.device, "close", None):
                    self.device.close()
            finally:
                _SESSION_LOCK.release()


# ---------------------------------------------------------------- 应用侧入口
class ProbeRunner:
    """应用/命令行共用：校准 → 采集 → 解码 → 摘要。"""

    def __init__(self, calibration=None, calibration_error="", device_factory=None,
                 block_bytes=None, max_blocks=MAX_BLOCKS, budget_s=BUDGET_S,
                 clock=time.monotonic, board="", software="", capture_enabled=True,
                 calibration_message=""):
        self.calibration = calibration if calibration is not None else {}
        self.calibration_error = calibration_error
        self.calibration_message = calibration_message   # 出错处写好的具体原因（带引脚名、板卡名），给界面用
        # 开关打开但没校准：仍可采原始块做「接线自检」，只是不给任何数值
        self.capture_enabled = bool(capture_enabled)
        self.device_factory = device_factory or self._default_device
        self.block_bytes = int(block_bytes or (self.calibration.get("block_bytes") or BLOCK_BYTES))
        self.max_blocks = int(max_blocks)
        self.budget_s = float(budget_s)
        self.clock = clock
        self.board, self.software = board, software

    @classmethod
    def from_config(cls, cfg, device_factory=None):
        """按配置构造；没开开关就直接给一个「不可用」的 runner，不碰硬件也不读文件。"""
        if not cfg.get("ee_probe_enabled"):
            return cls(calibration_error="disabled", device_factory=device_factory,
                       capture_enabled=False)
        try:
            calibration = load_calibration(cfg.get("ee_probe_calibration") or "")
            verify_calibration(calibration, board=cfg.get("ee_probe_board", ""),
                               software=cfg.get("ee_probe_software", ""))
        except ProbeError as exc:
            log.warning("探针校准不可用：%s", exc.message)
            return cls(calibration_error=exc.reason, calibration_message=exc.message,
                       device_factory=device_factory)
        return cls(calibration=calibration, device_factory=device_factory)

    def _default_device(self):
        return RealSpi(freq=self.calibration.get("requested_hz") or SPI_FREQ_HZ,
                       block_bytes=self.block_bytes)

    @property
    def enabled(self):
        return bool(self.calibration) and not self.calibration_error

    def unavailable_measurement(self):
        reason = self.calibration_error or "calibration_missing"
        message = self.calibration_message or probe.reason_text(reason)
        out = {"schema": probe.SCHEMA, "algorithm": probe.ALGORITHM, "source": "",
               "kind": "uart", "status": "error", "reason": reason, "message": message,
               "used_blocks": [], "values": {},
               "quality": {"valid_frames": 0, "bad_frames": 0, "blocks_total": 0,
                           "blocks_used": 0, "blocks_skipped": 0}}
        return out

    def measure(self, cancel=None, on_stage=None, receiver_info=None):
        """跑一次完整测量，返回 {capture, measurement, summary, calibration, stats}。

        开关打开但没有校准：照样采原始块（接线自检），但不解码、不给任何数值。
        开关关闭：一个引脚都不碰。
        """
        result = {"capture": None, "calibration": self.calibration, "stats": [],
                  "measurement": None, "summary": None}
        if not self.capture_enabled:
            measurement = self.unavailable_measurement()
            result.update(measurement=measurement,
                          summary=probe.summarize_probe(measurement, receiver_info))
            return result
        session = CaptureSession(self.device_factory(), block_bytes=self.block_bytes,
                                 max_blocks=self.max_blocks, budget_s=self.budget_s,
                                 cancel=cancel, clock=self.clock, on_stage=on_stage)
        capture = session.run()
        blocks = capture.get("blocks") or []
        result["stats"] = self._stats(blocks)
        if not self.enabled:
            measurement = self.unavailable_measurement()
        else:
            measurement = probe.measure_uart(blocks, self.calibration)
        if capture["status"] in ("cancelled", "timeout", "error") \
                and measurement.get("status") != "ok":
            measurement = self._as_failure(measurement, capture.get("reason") or "device_error",
                                            capture.get("message") or "")
        measurement["capture"] = {"status": capture["status"],
                                  "reason": capture.get("reason", ""),
                                  "elapsed_s": capture.get("elapsed_s", 0.0),
                                  "transfers": capture.get("transfers", 0),
                                  "blocks": len(blocks)}
        result.update(capture=capture, measurement=measurement,
                      summary=probe.summarize_probe(measurement, receiver_info))
        return result

    def _stats(self, blocks):
        """逐块的接线自检：多少个点、多少边沿、高低比例（不看校准）。"""
        order = (self.calibration or {}).get("spi_bit_order") or probe.SPI_BIT_ORDER
        out = []
        for block in blocks or ():
            if block.get("error") or not block.get("raw"):
                out.append({"index": block.get("index"), "samples": 0, "edges": 0,
                            "text": "这块没读到数据（%s）" % (block.get("error") or "空读")})
                continue
            stats = probe.signal_stats(block["raw"], order)
            out.append(dict(stats, index=block.get("index"),
                            text=probe.signal_text(stats)))
        return out

    @staticmethod
    def _as_failure(measurement, reason, message=""):
        """采集没跑完：清空数值，只留原因。message 是采集层写好的具体原因（哪个引脚、哪块板），没有才用通用文案。"""
        out = {"schema": probe.SCHEMA, "algorithm": probe.ALGORITHM,
               "source": measurement.get("source", ""), "kind": "uart",
               "status": "not_checked" if reason in ("cancelled", "timeout") else "error",
               "reason": reason, "message": message or probe.reason_text(reason),
               "used_blocks": [], "values": {},
               "quality": measurement.get("quality", {})}
        return out

    def waveform(self, blocks, used=None, max_runs=440):
        """画波形用：优先取「这次真正被采用」的那一块，没有就取第一块干净的。"""
        wanted = [int(index) for index in (used or []) if index is not None]
        clean = [block for block in (blocks or ()) if not block.get("error")]
        pick = next((block for block in clean if block.get("index") in wanted), None)
        if pick is None and clean:
            pick = clean[0]
        if pick is None:
            return []
        return probe.waveform_runs(pick["raw"], self.calibration, max_runs=max_runs)


def digest(raw):
    return hashlib.sha256(bytes(raw or b"")).hexdigest()
