"""音频输出：把 S16 单声道 PCM 流式写进 aplay 子进程。

为什么不用 maix 的 audio.Player：官方实测 Player.play() 的 C 绑定在阻塞播放期间不释放 GIL，
会把 UI 线程和事件循环一起冻住；写管道则会让出 GIL。声卡是 card 0 device 1，走 plughw 自动转换采样率。

MAP 的 TTS（response_format=wav）按 SSE 分片下发，**拼起来是一整个 WAV**：只有第一片带 RIFF 头，
且 RIFF/data 的长度字段可能是 0xffffffff，所以这里用增量解析器逐片剥头，不依赖长度字段。
"""
import math
import os
import subprocess
import threading
import wave

APLAY_DEVICE = os.environ.get("PINEACAM_APLAY_DEVICE", "plughw:0,1")


def vol_gain(vol):
    """0-100 音量 -> 幅度增益（感知曲线，50% 约三分之一幅度）。"""
    v = max(0, min(100, int(vol))) / 100.0
    return v ** 1.6


def apply_gain(pcm16, gain):
    if abs(gain - 1.0) < 1e-3 or not pcm16:
        return pcm16
    try:
        import numpy as np
        a = np.frombuffer(pcm16, dtype="<i2").astype(np.float32)
        a *= gain
        return np.rint(np.clip(a, -32768, 32767)).astype("<i2").tobytes()
    except Exception:
        return pcm16


class WavStreamParser:
    """增量剥 WAV 头。feed(片) 返回可播放的 PCM；rate 属性在头解析完后可用。"""

    HEADER_LIMIT = 128 * 1024

    def __init__(self, fallback_rate=24000):
        self.rate = None
        self.fallback_rate = fallback_rate
        self._buf = b""
        self._done = False

    def feed(self, chunk):
        if self._done:
            return chunk
        self._buf += chunk
        buf = self._buf
        if buf[:4] != b"RIFF":
            # 不是 WAV：当成裸 PCM
            self._done = True
            self.rate = self.fallback_rate
            out, self._buf = buf, b""
            return out
        pos = 12
        rate = None
        untrusted = False
        while len(buf) >= pos + 8:
            cid, size = buf[pos:pos + 4], int.from_bytes(buf[pos + 4:pos + 8], "little")
            if cid == b"fmt " and len(buf) >= pos + 8 + 16:
                rate = int.from_bytes(buf[pos + 12:pos + 16], "little")
            if cid == b"data":
                self._done = True
                self.rate = rate or self.fallback_rate
                out, self._buf = buf[pos + 8:], b""
                return out
            if size > self.HEADER_LIMIT:
                # 长度字段不可信（模块说明里说了可能是 0xffffffff）：按它跳会把后面的 data 整个跳过去
                untrusted = True
                break
            pos += 8 + size + (size & 1)
        if untrusted:
            # 改按 data 标记定位；再退到“当裸 PCM”会把整段 RIFF 头当音频放出来，是一阵噪音
            idx = buf.find(b"data", 12)
            if idx != -1 and len(buf) >= idx + 8:
                self._done = True
                self.rate = rate or self.fallback_rate
                out, self._buf = buf[idx + 8:], b""
                return out
        if len(buf) > self.HEADER_LIMIT:      # 畸形头：放弃解析，按裸 PCM 处理
            self._done = True
            self.rate = self.fallback_rate
            out, self._buf = buf, b""
            return out
        return b""

    def flush(self):
        if self._done or self._buf[:4] != b"RIFF":
            out, self._buf = self._buf, b""
        else:
            self._done, self.rate = True, self.fallback_rate
            out, self._buf = b"", b""
        return out


class AplaySink:
    """流式 PCM 播放器。首次 write 时按解析出的采样率启动 aplay。"""

    def __init__(self, volume=80, device=APLAY_DEVICE):
        self.volume = volume
        self.device = device
        self.proc = None
        self.draining = None        # close() 期间还在排空尾音的进程，给 stop() 用
        self.rate = None
        self.bytes = 0
        self._lock = threading.Lock()

    def _start(self, rate):
        cmd = ["aplay", "-q", "-D", self.device, "-t", "raw",
               "-r", str(rate), "-f", "S16_LE", "-c", "1"]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.rate = rate

    def write(self, pcm, rate=None):
        if not pcm:
            return
        with self._lock:
            if self.proc is None:
                self._start(rate or 24000)
            proc = self.proc
            if proc is None:              # 刚被 stop()（另一线程）关掉：丢弃这块数据
                return
            data = apply_gain(pcm, vol_gain(self.volume))
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass
            self.bytes += len(data)

    def playing(self):
        return self.proc is not None and self.proc.poll() is None

    def close(self, drain_timeout=None):
        """正常结束：关 stdin，让 aplay 把管道里剩余的音频放完。返回是否放完。

        drain_timeout 默认按已写入的音频时长估算（整段时长 + 5 秒余量），长回答不会被截断。
        """
        if drain_timeout is None:
            drain_timeout = min(120.0, self.bytes / 2 / max(1, self.rate or 24000) + 5.0)
        proc, self.proc = self.proc, None
        if proc is None:
            return True
        self.draining = proc                    # 排空期间 stop() 必须能打断它
        drained = True
        try:
            proc.stdin.close()
        except OSError:
            drained = False
        try:
            proc.wait(timeout=drain_timeout)
        except subprocess.TimeoutExpired:
            drained = False
            proc.kill()
        finally:
            if self.draining is not proc:          # stop() 在排空期间把它拿走了：没放完
                drained = False
            else:
                self.draining = None
        return drained

    def stop(self):
        """立即停止（打断）：不等尾音，正在排空的那一段也立刻终止。"""
        proc, self.proc = self.proc, None
        proc = proc or self.draining
        self.draining = None
        if proc is None:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            proc.kill()


def play_wav_file(path, volume=80, device=APLAY_DEVICE, timeout=None):
    """播放一个完整的 WAV 文件（阻塞）。用于调试和一次性提示音。"""
    with wave.open(path, "rb") as w:
        rate = w.getframerate()
        pcm = w.readframes(w.getnframes())
    sink = AplaySink(volume, device)
    try:
        sink.write(pcm, rate)
        return sink.close(drain_timeout=timeout or 60.0)
    finally:
        sink.stop()


def beep(duration=0.12, freq=880, rate=24000, volume=80):
    """提示音：拍照时给一声反馈。"""
    n = int(rate * duration)
    fade = int(rate * 0.01)
    pcm = bytearray()
    for i in range(n):
        env = min(1.0, i / fade, (n - i) / fade)
        s = int(9000 * env * math.sin(2 * math.pi * freq * i / rate))
        pcm += int(s).to_bytes(2, "little", signed=True)
    sink = AplaySink(volume)
    try:
        sink.write(bytes(pcm), rate)
        sink.close(drain_timeout=3.0)
    except Exception:
        pass
    finally:
        sink.stop()
