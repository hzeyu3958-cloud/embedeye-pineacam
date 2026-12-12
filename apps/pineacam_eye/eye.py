"""松果之眼：预览 -> 触摸拍照 -> MiniCPM-V 描述 -> VoxCPM 语音播报 -> 回到预览。

线程模型：
  - 主线程：读摄像头、刷屏、响应触摸（必须一直活着，否则界面卡死）；
  - 工作线程：请求模型、合成语音、写 aplay 管道（网络等待和播放都不挡 UI）。
摄像头在拍照后立刻 close()，等模型和播报结束再重新打开——这是松果CAM 的板端约定。
"""
import logging
import os
import threading
import time

from maix import app, camera

from pcamp.audio_out import AplaySink, WavStreamParser, beep
from pcamp.busy import busy_guard, clear_busy, resume_updater
from pcamp.config import load
from pcamp.map_api import MapClient, MapError
from pcamp.ui import ACCENT, AMBER, BG, FG, MUTED, RED, Ui

log = logging.getLogger("pineacam.eye")

AUTO_RETURN_S = 1.6      # 播报结束后停留多久回到预览


class EyeApp:
    def __init__(self):
        self.cfg = load()
        self.ui = Ui()
        self.client = MapClient(self.cfg)
        self.cam = None
        self.cam_opened_at = 0.0
        self.state = "preview"          # preview | result
        self.busy = False               # 工作线程是否在跑
        self.text = ""
        self.status = ""
        self.error = ""
        self.done_at = 0.0
        self.last_img = None
        self.shots = 0
        self.cancel = threading.Event()
        self.worker = None
        self.sink_lock = threading.Lock()
        self.sink = None
        self.w, self.h = self.ui.w, self.ui.h
        # 屏幕方向取决于启动方式（启动器里是 480x640 竖屏，命令行直接跑是 640x480 横屏），按实际尺寸排版
        text_h = max(150, min(300, int(self.h * 0.3)))
        self.preview_h = self.h - self.ui.BAR_H - text_h
        # 调试/演示开关：PINEACAM_AUTOSHOOT=5 表示回到预览 5 秒后自动拍一张（0 = 关闭）
        self.autoshoot = float(os.environ.get("PINEACAM_AUTOSHOOT", "0") or 0)
        self.preview_since = time.monotonic()
        log.info("启动：屏幕 %dx%d，Key %s，代理 %s，自动拍照 %.0fs", self.w, self.h,
                 "已配置" if self.client.key else "未配置", self.cfg.get("proxy") or "无", self.autoshoot)

    # ------------------------------------------------------------ 摄像头
    def open_camera(self):
        if self.cam is not None:
            return True
        w, h = self.cfg["camera"]
        for attempt in range(4):
            try:
                self.cam = camera.Camera(w, h)
                self.cam_opened_at = time.monotonic()
                return True
            except Exception as exc:
                log.warning("打开摄像头失败(%d): %s", attempt, exc)
                self.cam = None
                time.sleep(0.6)
        self.error = "摄像头打不开：先退出其他用摄像头的应用"
        return False

    def close_camera(self):
        cam, self.cam = self.cam, None
        if cam is not None:
            try:
                cam.close()
            except Exception as exc:
                log.warning("关闭摄像头异常: %s", exc)
        time.sleep(0.3)                 # 让缓冲池完全释放，再重新初始化才安全
        return cam is not None

    def read_frame(self):
        try:
            frame = self.cam.read()
        except Exception as exc:
            log.warning("读帧失败: %s", exc)
            self.close_camera()
            self.open_camera()
            return None
        if frame is None:
            return None
        self.last_img = frame
        return frame

    def capture(self):
        """等曝光收敛后拍一张，期间持续刷新取景画面。返回 JPEG 字节。"""
        settle = float(self.cfg["ae_settle_s"])
        while not app.need_exit():
            frame = self.read_frame()
            if frame is not None:
                self.draw_preview()
            if frame is not None and time.monotonic() - self.cam_opened_at >= settle:
                try:
                    self.last_img = frame.copy()   # 定格这一帧；摄像头关闭后原缓冲会被回收
                except Exception:
                    pass
                return frame.to_jpeg(int(self.cfg["jpeg_quality"])).to_bytes()
            time.sleep(0.02)
        return None

    # ------------------------------------------------------------ 工作线程
    def start_worker(self, jpeg):
        self.cancel.clear()
        self.busy, self.error, self.text, self.status = True, "", "", "识别中…"
        self.done_at = 0.0
        self.ui._wrap_cache.clear()
        self.worker = threading.Thread(target=self._work, args=(jpeg,), name="eye-worker", daemon=True)
        self.worker.start()

    def stop_worker(self):
        if not self.busy:
            return
        self.cancel.set()
        with self.sink_lock:
            if self.sink is not None:
                self.sink.stop()
        if self.worker is not None:
            self.worker.join(timeout=3.0)
        self.busy = False

    def _work(self, jpeg):
        try:
            if not self.client.key:
                raise MapError("还没配置 MAP API Key：写入 /root/pineacam/config.json 的 api_key")
            text = self.client.describe(jpeg, self.cfg["prompt"], self.cfg["vision_model"])
            if self.cancel.is_set():
                return
            self.text = text
            log.info("识别结果: %s", text.replace("\n", " "))
            if self.cfg["speak"] and text:
                self.status = "播报中…"
                self._speak(text)
            self.status = "完成"
        except MapError as exc:
            self.error = str(exc)
            self.status = "出错"
            log.error("MAP: %s", exc)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {str(exc)[:60]}"
            self.status = "出错"
            log.exception("工作线程异常")
        finally:
            self.busy = False
            self.done_at = time.monotonic()

    def _speak(self, text):
        parser = WavStreamParser()
        sink = AplaySink(volume=int(self.cfg["volume"]))
        with self.sink_lock:
            self.sink = sink
        try:
            for chunk in self.client.tts_wav_stream(text, self.cfg["tts_model"], self.cfg["tts_voice"]):
                if self.cancel.is_set():
                    return
                pcm = parser.feed(chunk)
                if pcm:
                    sink.write(pcm, parser.rate)
            tail = parser.flush()
            if tail and not self.cancel.is_set():
                sink.write(tail, parser.rate)
            if not self.cancel.is_set() and sink.playing():
                sink.close()              # 等 aplay 把尾巴放完
            log.info("播报 %.1fs %d 字节 %s Hz", sink.bytes / 2 / (parser.rate or 24000), sink.bytes, parser.rate)
        finally:
            sink.stop()
            with self.sink_lock:
                if self.sink is sink:
                    self.sink = None

    # ------------------------------------------------------------ 界面
    def draw_preview(self):
        ui = self.ui
        ui.clear()
        if self.last_img is not None:
            ui.image_fit(self.last_img, 0, 0, self.w, self.preview_h)
        y = self.preview_h + 14
        if self.busy:
            ui.text(16, y, self.status, AMBER, 0.9)
        elif not self.client.key:
            ui.paragraph(16, y, self.w - 32, "未配置 MAP API Key：只能预览，拍照后会提示。", RED, 0.75)
        elif self.error:
            ui.paragraph(16, y, self.w - 32, self.error, RED, 0.75)
        else:
            ui.paragraph(16, y, self.w - 32, "对准要问的东西，点「拍一张」。\n松果之眼会说出它看到了什么。", MUTED, 0.8)
        ui.bar("停止" if self.busy else "拍一张", AMBER if self.busy else ACCENT)
        ui.show()

    def draw_result(self):
        ui = self.ui
        ui.clear()
        if self.last_img is not None:
            ui.image_fit(self.last_img, 0, 0, self.w, self.preview_h)
        y = self.preview_h + 10
        if self.error:
            ui.text(16, y, "出错了", RED, 0.9)
            ui.paragraph(16, y + 34, self.w - 32, self.error, FG, 0.8)
        else:
            color = AMBER if self.busy else ACCENT
            ui.text(16, y, self.status, color, 0.8)
            ui.paragraph(16, y + 32, self.w - 32, self.text or "…", FG, 0.9)
        ui.bar("停止" if self.busy else "再看", AMBER if self.busy else ACCENT)
        ui.show()

    # ------------------------------------------------------------ 状态切换
    def to_preview(self):
        self.error = ""
        self.text = ""
        self.state = "preview"
        self.preview_since = time.monotonic()
        self.open_camera()

    def on_main_button(self):
        if self.busy:                     # 播报中点一下 = 打断，回到预览
            self.stop_worker()
            self.to_preview()
        elif self.state == "preview":
            jpeg = self.capture()
            if jpeg is None:
                return
            self.close_camera()
            self.shots += 1
            threading.Thread(target=beep, daemon=True).start()
            self.state = "result"
            log.info("第 %d 张照片 %d 字节", self.shots, len(jpeg))
            self.start_worker(jpeg)
        else:
            self.to_preview()

    # ------------------------------------------------------------ 主循环
    def run(self):
        try:
            with busy_guard():
                self._loop()
        finally:
            try:
                self.stop_worker()
                self.close_camera()
                self.ui.close()
            finally:
                if clear_busy():               # 兜底：无论如何不让自己的 busy 文件留下来
                    resume_updater()

    def _loop(self):
        self.draw_preview()
        while not app.need_exit():
            bid = self.ui.poll()
            if bid == "exit":
                break
            if bid == "main":
                self.on_main_button()
                continue
            if self.state == "preview":
                if self.cam is None:
                    if not self.open_camera():
                        self.error = self.error or "摄像头打不开"
                    self.draw_preview()
                    time.sleep(0.3)
                    continue
                self.read_frame()
                self.draw_preview()
                if self.autoshoot > 0 and time.monotonic() - self.preview_since >= self.autoshoot:
                    log.info("自动拍照")
                    self.on_main_button()
                    continue
            else:
                self.draw_result()
                if (not self.busy and not self.error and self.done_at
                        and time.monotonic() - self.done_at >= AUTO_RETURN_S):
                    self.to_preview()
            time.sleep(0.03)
