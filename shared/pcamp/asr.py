"""离线语音识别：板载 SenseVoice（NPU）+ 麦克风采集（VAD 自动断句）。

真机事实（MaixCAM2 / MaixPy 4.12.6）：
  - SenseVoice 占用 NPU，必须先关闭 AI-ISP（maix_npu_ai_isp=0），否则构造时直接报错；
  - 服务首次启动 6~20s，之后常驻；识别一句 2~3s 的音频约 1.3s；
  - 录音必须用 Recorder(block=False) + 无参 record() 每 25ms 轮询；带时长的 record(ms) 录不到数据；
  - 录音器 finish() 之后要等一会儿才能重新创建，否则 "Busy: ai has been initialized"；
  - 麦克风增益 100 时外放会削波，55 左右干净。
"""
import logging
import os
import threading
import time

import numpy as np

log = logging.getLogger("embedeye.asr")

MODEL_PATH = os.environ.get("PINEACAM_SENSEVOICE_MODEL", "/root/models/sensevoice-maixcam2/model.mud")
INPUT_RATE = 16000


class SpeechRecognizer:
    """SenseVoice 的薄封装：后台加载，ready 之后才能识别。"""

    def __init__(self, model_path=MODEL_PATH, auto_disable_ai_isp=True):
        self.ready = False
        self.error = ""
        self._client = None
        self._lock = threading.Lock()
        if not os.path.exists(model_path):
            self.error = "板子上没有 SenseVoice 模型，只能用快捷提问"
            return
        if auto_disable_ai_isp:
            try:
                from maix import app
                if int(app.get_sys_config_kv("npu", "ai_isp", "0")):
                    app.set_sys_config_kv("npu", "ai_isp", "0")
                    log.warning("已关闭 AI-ISP（语音识别需要占用 NPU）")
            except Exception as exc:
                log.warning("关闭 AI-ISP 失败: %s", exc)

    def start(self):
        threading.Thread(target=self._load, name="asr-load", daemon=True).start()

    def _load(self):
        try:
            from maix import sensevoice
            client = sensevoice.Sensevoice(model=MODEL_PATH, stream=False)
            client.start()
            if not client.is_ready(block=True):
                raise RuntimeError("语音模型加载失败")
            self._client = client
            self.ready = True
            log.info("语音识别引擎就绪")
        except Exception as exc:
            self.error = f"语音引擎不可用：{type(exc).__name__}: {str(exc)[:60]}"
            log.error("%s", self.error)

    def recognize(self, pcm16):
        """PCM（16k 单声道 S16）-> 文本。"""
        if not self.ready:
            raise RuntimeError(self.error or "语音引擎还在准备，先试试快捷提问")
        with self._lock:
            try:
                text = self._client.refer(audio_data=pcm16) or ""
            except Exception as exc:
                raise RuntimeError(f"识别失败：{type(exc).__name__}") from exc
        return text.strip()

    def close(self):
        client, self._client, self.ready = self._client, None, False
        if client is not None:
            try:
                client.stop()
            except Exception:
                pass


class Listener:
    """一次“按住说话”的录音会话。在独立线程里跑，主线程只读 level / state / pcm。

    state: wait（还没听到人声）→ speech（正在说）→ done | empty | error
    结束条件：说完后静音 end_silence_s，或超过 max_s；一直没人声超过 wait_s 判定为 empty。
    """

    def __init__(self, wait_s=5.0, max_s=10.0, end_silence_s=1.2, mic_volume=55):
        self.wait_s, self.max_s, self.end_silence_s = wait_s, max_s, end_silence_s
        self.mic_volume = mic_volume
        self.level = 0.0            # 0~1，给界面画音量条
        self.state = "wait"
        self.pcm = b""
        self.error = ""
        self.finished = threading.Event()
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="listen", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        """用户主动结束：已经在说话就算说完，否则放弃。"""
        self._stop.set()

    def _open_recorder(self):
        from maix import audio
        last = None
        for attempt in range(6):
            try:
                rec = audio.Recorder(sample_rate=INPUT_RATE, channel=1,
                                     format=audio.Format.FMT_S16_LE, block=False)
                rec.volume(self.mic_volume)
                return rec
            except Exception as exc:
                last = exc
                time.sleep(0.5)
        raise RuntimeError(f"麦克风打不开：{str(last)[:60]}")

    def _run(self):
        rec = None
        try:
            rec = self._open_recorder()
            chunks = []                 # (时刻, 音频字节)：结束时按说话时间段截取
            t0 = time.monotonic()
            speech_at = None
            last_voice = None
            floor = 150.0
            while not self._stop.is_set():
                data = rec.record()
                now = time.monotonic()
                if not data:
                    time.sleep(0.025)
                    continue
                chunk = bytes(data)
                chunks.append((now, chunk))
                arr = np.frombuffer(chunk[:len(chunk) // 2 * 2], dtype="<i2")
                rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2))) if len(arr) else 0.0
                self.level = min(1.0, rms / 6000.0)
                elapsed = now - t0
                if elapsed < 0.35:                     # 开头 0.35s 估底噪
                    floor = max(floor, rms)
                if rms > max(floor * 2.5, 350.0):
                    if speech_at is None:
                        speech_at = now
                    last_voice = now
                    if self.state == "wait":
                        self.state = "speech"
                elif self.state == "speech" and now - last_voice >= self.end_silence_s:
                    self.state = "done"
                    break
                if self.state == "wait" and elapsed >= self.wait_s:
                    self.state = "empty"
                    break
                if speech_at and now - speech_at >= self.max_s:
                    self.state = "done"
                    break
            if self._stop.is_set():                    # 用户主动结束
                self.state = "done" if self.state == "speech" else "empty"
            if self.state == "done":
                lo, hi = speech_at - 0.3, last_voice + 0.05
                self.pcm = b"".join(c for t, c in chunks if lo <= t <= hi)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {str(exc)[:80]}"
            self.state = "error"
            log.exception("录音失败")
        finally:
            if rec is not None:
                try:
                    rec.finish()
                except Exception:
                    pass
            self.level = 0.0
            self.finished.set()
