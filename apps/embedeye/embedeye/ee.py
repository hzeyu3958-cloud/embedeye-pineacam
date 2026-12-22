"""EmbedEye 主流程：预览 → 语音/快捷提问 → 拍照 → 强版视觉模型 + 知识库 → 屏幕分页显示 + 口播 → 再问 / 笔记。

线程模型
  - 主线程：读摄像头、刷屏、响应触摸，任何时刻都不能被网络或播放阻塞；
  - 录音线程（Listener）：VAD 自动断句，只暴露音量条和结果；
  - 工作线程：语音识别 → 规则路由 → 知识库检索 → 模型回答 → 语音播报。
拍照后立即关闭摄像头，等回答和播报结束、用户点“再问”时再打开（松果CAM 的板端约定）。
"""
import logging
import os
import threading
import time

from maix import app, camera

from pcamp.asr import Listener, SpeechRecognizer
from pcamp.audio_out import AplaySink, WavStreamParser, beep
from pcamp.busy import busy_guard, clear_busy, resume_updater
from pcamp.config import load
from pcamp.map_api import MapClient, MapError
from pcamp.ui import ACCENT, AMBER, BG, FG, MUTED, RED, Button, Ui, rgb

from . import board_reset, memory, pipeline, probe as probe_mod, probe_hw, records, serial_probe, watch
from .kb import KnowledgeBase

log = logging.getLogger("embedeye")

HEADER_H = 38
CHIP_H = 58
NOTICE_H = 66
AUTO_RETURN_S = 4.0            # 自动提问模式下，回答显示多久后回到预览
WATCH_INTERVAL_S = 1.0         # 主动发现：预览页每隔这么久看一眼串口
CHIPS = [
    ("接线检查", "帮我看看这个接线有没有问题"),
    ("报错分析", "这个报错是什么意思，怎么解决"),
    ("代码解释", "解释一下这段代码"),
    ("下一步",   "下一步该做什么"),
]


def checkup_color(text):
    """体检项的配色：说“异常”红、说“正常”绿，其余（不确定/待看图确认/未启用）黄。"""
    if "异常" in text:
        return RED
    if "正常" in text:
        return ACCENT
    return AMBER


class Job:
    """一次工作线程的执行凭据。取消后，旧线程不许再写任何界面状态。"""

    def __init__(self):
        self.cancel = threading.Event()


class EmbedEyeApp:
    JOIN_TIMEOUT = 3.0            # 等待工作线程退出的上限（测试里调小）
    RESET_WAIT_S = 4.0            # 复位后等新 [boot] 的上限
    RECHECK_DELAY_S = 5.0         # 见到 [boot] 后再等多久才复查（F06 要 3 秒才进 HardFault）
    PHOTO_WAIT_S = 3.0            # 等相机出第一帧的上限（真实相机 open 后要几百毫秒）

    def __init__(self):
        self.cfg = load()
        self.ui = Ui()
        self.client = MapClient(self.cfg)
        self.w, self.h = self.ui.w, self.ui.h
        here = os.path.dirname(os.path.abspath(__file__))
        self.kb = KnowledgeBase(os.path.join(os.path.dirname(here), "kb"))
        self.data_dir = os.environ.get("PINEACAM_EE_DATA", "/maixapp/apps/embedeye/data")
        self.session = memory.Session()
        self.serial = self._start_serial()   # 目标板调试串口；关掉或打不开时为 None
        self.reset = self._start_reset()     # 目标板 NRST 自动复位；没配引脚时不可用
        self.probe = self._start_probe()     # 单路信号探针（测发送速率）；默认关闭时为 None
        self.watcher = watch.Watcher()       # 主动发现：预览页盯着串口自己报警
        self.watch_at = 0.0
        self.watch_bytes = -1                # 上次主动发现时串口一共收到多少字节
        self.last_result = None       # 最近一次诊断的完整结果（记录用）
        # 探针这次的结果：开始下次请求/取消/失败都要清空，界面上绝不能留旧值
        self.probe_capture = None
        self.probe_measure = None
        self.probe_summary = None
        self.probe_wave = []
        self.probe_calibration = {}
        self.probe_saved = None
        self.probe_dir = ""
        self.probe_kind = "scope"      # scope=波形页 / logic=串口分析页
        self.probe_blocks = []         # 逐块解码统计，串口分析页用
        self.probe_stats = []          # 逐块接线自检（不看校准：边沿/高低比例/游程）
        self.asr = SpeechRecognizer(auto_disable_ai_isp=bool(self.cfg.get("ee_auto_ai_isp", True)))
        self.asr.start()

        self.cam = None
        self.cam_opened_at = 0.0
        self.last_img = None          # 最新一帧（预览用）
        self.fresh = False            # self.last_img 是否是还没缩放过的新帧
        self.frames = 0               # 收到的帧数（心跳用）
        self.small = None             # 缩放后的预览图 + 左上角坐标
        self.photo = None             # 本次提问拍下的照片（回答页缩略图）
        self.photo_small = None

        self.state = "preview"        # preview | listen | think | answer | notes
        self.listener = None
        self.worker = None
        self.job = None               # 当前有效的工作线程凭据，过期的线程不许写状态
        self.busy = False
        self.sink = None
        self.sink_lock = threading.Lock()
        self.announcing = False       # 主动发现正在念提示；同一时间只念一句
        self.announce_thread = None
        self.done_at = 0.0

        self.question = ""
        self.intent = ""
        self.intent_label = ""
        self.answer = None
        self.error = ""
        self.status = ""
        self.notice = ""
        self.notice_color = FG
        self.notice_until = 0.0
        self.page = 0
        self.note_path = ""
        self.note_blocks = []

        # 调试/演示：回到预览后自动依次提问（PINEACAM_EE_AUTO="问题1|问题2"），可用固定图片代替拍照
        auto = os.environ.get("PINEACAM_EE_AUTO", "")
        self.auto_questions = [q for q in auto.split("|") if q.strip()]
        self.auto_delay = float(os.environ.get("PINEACAM_EE_DELAY", "4") or 4)
        self.auto_image = os.environ.get("PINEACAM_EE_IMAGE", "").strip()
        self.auto_index = 0
        self.auto_notes = bool(os.environ.get("PINEACAM_EE_NOTES"))      # 自动提问跑完一轮后自动生成笔记（测试用）
        self.notes_done = False
        self.preview_since = time.monotonic()

        self._layout()

        log.info("启动：屏幕 %dx%d，Key %s，代理 %s，知识库 %d 条", self.w, self.h,
                 "已配置" if self.client.key else "未配置", self.cfg.get("proxy") or "无", len(self.kb.sections))
        log.info("自动提问 %s，测试图 %r 可用=%s", self.auto_questions or "关闭", self.auto_image, self.using_test_image())

    # ------------------------------------------------------------ 布局
    def _layout(self):
        w, h, gap, bw = self.w, self.h, 12, 112
        bar_y = h - self.ui.BAR_H
        self.btn_exit = Button("exit", w - bw - gap, bar_y + 12, bw, 60, "退出")
        self.btn_notes = Button("notes", self.btn_exit.x - bw - gap, bar_y + 12, bw, 60, "笔记")
        self.btn_main = Button("main", gap, bar_y + 12, self.btn_notes.x - 2 * gap, 60, "提问")
        self.chip_row_y = bar_y - CHIP_H
        self.btn_probe = None
        self.btn_logic = None
        tools = 2 if self.probe is not None else 0
        slots = len(CHIPS) + tools
        cw = (w - gap * (slots + 1)) // slots
        self.chips = [Button("chip:%d" % i, gap + i * (cw + gap), self.chip_row_y + 9, cw, 40, label)
                      for i, (label, _) in enumerate(CHIPS)]
        if self.probe is not None:                  # 工具单独两个按钮，不混进快捷提问
            x = gap + len(CHIPS) * (cw + gap)
            self.btn_probe = Button("probe", x, self.chip_row_y + 9, cw, 40, "波形")
            self.btn_logic = Button("logic", x + cw + gap, self.chip_row_y + 9, cw, 40, "串口分析")
        # 取景区：页眉之下、提示区之上
        self.area = (0, HEADER_H, w, self.chip_row_y - NOTICE_H - HEADER_H)
        self.page_btn = Button("page", 0, HEADER_H, w, bar_y - HEADER_H, "")

    def _start_serial(self):
        """启动串口采集：设备、引脚、波特率都可配置，打不开不影响其它功能。"""
        if not self.cfg.get("ee_serial", True):
            return None
        try:
            probe = serial_probe.SerialProbe(
                device=self.cfg.get("ee_serial_device") or serial_probe.DEFAULT_DEVICE,
                baud=int(self.cfg.get("ee_serial_baud") or serial_probe.DEFAULT_BAUD),
                pins=[tuple(p) for p in (self.cfg.get("ee_serial_pins") or serial_probe.DEFAULT_PINS)],
                auto_baud=bool(self.cfg.get("ee_serial_auto_baud", True)))
            return probe.start()
        except Exception as exc:
            log.warning("串口采集没起来: %s", exc)
            return None

    def _start_reset(self):
        """自动复位（NRST）：配置里没给引脚就是个空壳，一个 GPIO 都不碰。"""
        try:
            return board_reset.BoardReset(self.cfg.get("ee_reset_pin", ""),
                                         hold_ms=int(self.cfg.get("ee_reset_hold_ms")
                                                     or board_reset.DEFAULT_HOLD_MS))
        except Exception as exc:
            log.warning("自动复位没起来: %s", exc)
            return None

    def _start_probe(self):
        """探针：默认关闭。关闭时不读校准文件、不初始化 SPI（from_config 里就是这条分支）。"""
        if not self.cfg.get("ee_probe_enabled"):
            return None
        try:
            runner = probe_hw.ProbeRunner.from_config(self.cfg)
        except Exception as exc:                     # 配置写错也不能让应用起不来
            log.warning("探针没起来: %s", exc)
            runner = probe_hw.ProbeRunner(calibration_error="calibration_invalid",
                                          calibration_message="探针配置读不出来：%s" % str(exc)[:100])
        detail = runner.calibration_message or probe_mod.reason_text(runner.calibration_error)
        log.info("探针：%s", "可用" if runner.enabled else "没有可用校准，只做接线自检（%s）" % detail)
        return runner

    def using_test_image(self):
        """调试模式：用固定图片代替拍照。"""
        return bool(self.auto_image) and os.path.isfile(self.auto_image)

    def thumb_h(self):
        return int(min(170, self.h * 0.27))

    # ------------------------------------------------------------ 摄像头
    def open_camera(self):
        if self.cam is not None:
            return True
        w, h = self.cfg["ee_capture"]
        for attempt in range(4):
            try:
                self.cam = camera.Camera(w, h)
                self.cam_opened_at = time.monotonic()
                self.last_img = None                   # 上一轮关摄像头后缓冲已回收，别拿旧帧
                return True
            except Exception as exc:
                log.warning("打开摄像头失败(%d): %s", attempt, exc)
                self.cam = None
                time.sleep(0.6)
        return False

    def close_camera(self):
        cam, self.cam = self.cam, None
        if cam is not None:
            try:
                cam.close()
            except Exception as exc:
                log.warning("关闭摄像头异常: %s", exc)
        time.sleep(0.3)                 # 让缓冲池完全释放，再重新初始化才安全
        self.last_img, self.small = None, None

    def read_frame(self):
        """非阻塞读一帧；返回是否拿到了新帧。"""
        if self.cam is None:
            return False
        try:
            frame = self.cam.read(block=False)   # 阻塞版会把 GIL 带进整帧等待
        except Exception as exc:
            log.warning("读帧失败: %s", exc)
            self.close_camera()
            return False
        if frame is None:
            return False
        self.last_img, self.fresh = frame, True
        self.frames += 1
        return True

    def wait_ready_frame(self, settle=None):
        """等相机出图、并且曝光稳定，成功返回 True。

        真实相机 open() 之后要过一会儿才有帧，只读一次多半是 None（复位后复查就卡在这里）；
        刚出图的一两秒曝光还没收敛（发白），也不能拿来做判断，所以要等满 ae_settle_s。
        """
        settle = float(self.cfg.get("ae_settle_s", 1.2)) if settle is None else float(settle)
        deadline = time.monotonic() + self.PHOTO_WAIT_S
        while True:
            self.read_frame()
            if self.last_img is not None and time.monotonic() - self.cam_opened_at >= settle:
                return True
            if self.cam is None or time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def _shrink(self, img, x, y, w, h):
        iw, ih = img.width(), img.height()
        s = min(w / iw, h / ih)
        small = img.resize(max(1, int(iw * s)), max(1, int(ih * s)))
        return small, x + (w - small.width()) // 2, y + (h - small.height()) // 2

    # ------------------------------------------------------------ 工作线程
    def start_worker(self, target, *args):
        """开一个新的工作线程；target(job, *args)，用 job 判断自己是否已经过期。"""
        self.stop_worker()                     # 上一个问答立即过期，它的线程不许再写状态
        job = Job()
        self.job = job
        self.busy, self.error, self.answer, self.status = True, "", None, ""
        self.intent = ""
        self.done_at = 0.0
        self.worker = threading.Thread(target=self._run_job, args=(job, target, args),
                                       name="ee-worker", daemon=True)
        self.worker.start()

    def _run_job(self, job, target, args):
        try:
            target(job, *args)
        except Exception:
            log.exception("工作线程异常")
            if self.alive(job):
                self._fail("内部错误，请再试一次", job)
        finally:
            if self.alive(job):
                self.busy = False
                self.done_at = time.monotonic()

    def alive(self, job):
        """job 仍是当前 job 且未被取消，才允许写界面状态。"""
        return job is self.job and not job.cancel.is_set()

    def stop_worker(self):
        job = self.job
        if job is not None:
            job.cancel.set()
        with self.sink_lock:
            if self.sink is not None:
                self.sink.stop()
        worker, self.worker = self.worker, None
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=self.JOIN_TIMEOUT)
        self.busy = False

    def _fail(self, message, job):
        if not self.alive(job):
            return
        self.error = message[:200]
        self.status = "出错"
        self.state, self.page = "answer", 0
        log.error("%s", message)

    def _ask(self, job, pcm=None, jpeg=None, preset=None):
        try:
            if preset is None:
                self.status = "识别中…"
                self.question = self.asr.recognize(pcm) if pcm else ""
                log.info("识别到问题: %s", self.question)
                if not self.question:
                    raise RuntimeError("没听清，请离麦克风近一点再说一次")
                # 先判「测串口」：本地测量不需要密钥，不能卡在下面的密钥检查上
                if probe_mod.is_probe_request(self.question):
                    self._clear_probe_result()
                    self.answer, self.error = None, ""
                    self.probe_kind = "logic" if "逻辑" in self.question else "scope"
                    self._probe_job(job, True, self.question, self.probe_kind)
                    return
            else:
                self.question = preset
            if not self.client.key:
                raise MapError("还没配置 MAP API Key：写入 /root/pineacam/config.json 的 api_key")
            if not self.alive(job):
                return
            self.status = "分析中…"
            serial_text = self.serial_full()
            result = pipeline.diagnose(self.client, self.kb, self.question, jpeg,
                                       serial_text=serial_text,
                                       serial_info=self._serial_info(),
                                       on_stage=lambda stage: self._set_status(job, stage),
                                       history=self.session.context(),
                                       model=self.cfg["ee_model"])
            if result.intent == "checkup":
                result = self._recheck_after_reset(job, result, jpeg)
            if not self.alive(job):
                return
            if result.answer.is_empty():
                raise RuntimeError("模型没有返回有效内容，请再问一次")
            self.last_result = result
            self.intent = result.intent
            self.intent_label = result.intent_label
            self.answer = result.answer
            self.session.add(self.question, result.answer)
            self.state, self.page = "answer", 0
            self._save_record(result, jpeg, serial_text)
            log.info("回答(%s): %s", result.intent_label, result.answer.conclusion)
            if self.cfg["speak"] and result.answer.oral:
                self.status = "播报中…"
                self._speak(job, result.answer.oral)
            if self.alive(job):
                self.status = "完成"
        except MapError as exc:
            self._fail(str(exc), job)
        except Exception as exc:
            self._fail(f"{type(exc).__name__}: {str(exc)[:90]}", job)
            log.exception("提问流程异常")

    def _set_status(self, job, text):
        """把“正在查哪一项”显示到界面上（体检用）；这次提问作废后不再写。"""
        if self.alive(job):
            self.status = text

    # ------------------------------------------------------------ 探针
    def _clear_probe_result(self):
        """失败、取消、开始下次请求都要清掉旧值：界面上绝不能留着上一次的数字。"""
        self.probe_capture = None
        self.probe_measure = None
        self.probe_summary = None
        self.probe_wave = []
        self.probe_calibration = {}
        self.probe_blocks = []
        self.probe_stats = []
        self.probe_saved = None
        self.probe_dir = ""

    def probe_note(self):
        """预览页的一行提示：不能采集时说清为什么；没有可用校准时说明只做接线自检，并把接线写上。"""
        runner = self.probe
        if runner is None:
            return ""
        if not runner.capture_enabled:
            return "波形/串口分析不可用：%s" % probe_mod.reason_text(runner.calibration_error)
        if not runner.enabled:
            # 开关打开但没有可用校准：波形和接线自检照样有，只是不报数值。
            # 具体原因（缺文件、未核验、板卡不符）点按钮后在结果页上给，这里不挤。
            return ("波形/串口分析没有可用校准：只画波形、做接线自检，不报数值。"
                    "接线 PA9 经 1 kΩ → B19，两边共地，只用 3.3 V。")
        return ""

    def on_probe(self, kind="scope"):
        """点「波形」/「串口分析」：同一次采集，两个页面。本地任务，不要密钥。"""
        if self.probe is None or self.busy or self.state == "listen":
            return
        question = "测一下串口波特率"
        self.stop_announce()
        self.close_camera()                    # 采集期间不再读帧，少一份负载
        self._clear_probe_result()
        self.probe_kind = "logic" if kind == "logic" else "scope"
        self.answer, self.error = None, ""
        self.question = question
        self.state, self.status, self.page = "think", "采集中…", 0
        self.start_worker(self._probe_job, False, question)

    def _probe_job(self, job, explain, question="测一下串口波特率", kind=None):
        """采集 → 解码 → 存档 →（可选）请模型解释。用 job 判断自己是否已经过期。"""
        if kind in ("scope", "logic"):
            self.probe_kind = kind
        runner = self.probe
        try:
            if runner is None:
                raise RuntimeError("探针未启用")
            self._set_status(job, "采集中…")
            result = runner.measure(cancel=job.cancel,
                                    on_stage=lambda text: self._set_status(job, text),
                                    receiver_info=self._serial_info())
            if not self.alive(job):            # 取消后迟到的结果一律不写界面
                return
            self.probe_capture = result.get("capture")
            self.probe_measure = result.get("measurement")
            self.probe_summary = result.get("summary")
            self.probe_calibration = result.get("calibration") or {}
            blocks = (result.get("capture") or {}).get("blocks") or []
            self.probe_wave = runner.waveform(
                blocks, used=(self.probe_measure or {}).get("used_blocks"))
            self.probe_stats = result.get("stats") or []
            self.probe_blocks = [probe_mod.analyze_uart_block(block, self.probe_calibration)
                                 for block in blocks]
            self.probe_saved = self._save_probe_record(question, result)
            self.state, self.page, self.status = "answer", 0, "完成"
            measurement = self.probe_measure or {}
            log.info("探针：%s %s %s", measurement.get("status"),
                     measurement.get("reason") or "", measurement.get("values") or {})
            if explain:
                self._explain_probe(job, question)
        except Exception as exc:
            log.exception("探针流程异常")
            if self.alive(job):
                self._fail(f"波形/串口分析失败：{type(exc).__name__}: {str(exc)[:70]}", job)

    def _explain_probe(self, job, question):
        """可选：把当次摘要交给模型解释。模型不可用时保留本地测量值。"""
        summary = self.probe_summary or {}
        if not self.client.key:
            self.flash("未配置 MAP API Key：只显示本地测量结果", AMBER, 6)
            return
        try:
            self._set_status(job, "解释中…")
            result = pipeline.diagnose(self.client, self.kb, question, None,
                                       serial_text=self.serial_snapshot(),
                                       serial_info=self._serial_info(),
                                       on_stage=lambda text: self._set_status(job, text),
                                       history=self.session.context(),
                                       model=self.cfg["ee_model"], probe=summary)
            if not self.alive(job):
                return
            if result.answer.is_empty():
                raise RuntimeError("模型没有返回有效内容")
            self.answer = result.answer
            self.intent, self.intent_label = result.intent, result.intent_label
            self.last_result = result
            self.session.add(question, result.answer)
            self._save_record(result, None, self.serial_snapshot())
            if self.cfg["speak"] and result.answer.oral and self.alive(job):
                self._speak(job, result.answer.oral)
            if self.alive(job):
                self.status = "完成"
        except Exception as exc:
            log.warning("探针解释失败: %s", exc)
            if self.alive(job):
                self.flash("模型解释失败，本地测量结果还在", AMBER, 6)

    def _save_probe_record(self, question, result):
        """探针独立存档；写盘失败只在界面上显示「未保存」，不能说可回放。"""
        try:
            directory = records.new_dir(self.data_dir, tag="probe")
            saved = records.save_probe(directory, result.get("capture"),
                                       result.get("measurement"),
                                       calibration=result.get("calibration"),
                                       summary=result.get("summary"), question=question,
                                       request_id=os.path.basename(directory))
            self.probe_dir = saved.get("dir", "")
            return bool(saved.get("ok"))
        except Exception as exc:
            log.warning("探针记录保存失败: %s", exc)
            return False

    def _recheck_after_reset(self, job, result, jpeg):
        """体检发现异常时，先给目标板一个复位脉冲，再体检一次。

        演示里最常见的假异常：上一个用例是 HardFault，换回正常固件后没有复位，旧日志还在
        串口缓冲里。只看最后一个 [boot] 之后的内容还不够——得先制造一个新的 [boot]。

        复位成功不等于已经恢复正常：F06 要跑 3 秒才进 HardFault，马上复查会把坏的看成好的，
        所以见到 [boot] 之后还要再等几秒（ee_reset_recheck_s，默认 5 秒）。等完重新拍一张
        照片——灯亮不亮、屏幕有没有显示看的是画面，复位前的旧照片不能用。

        复位不了（没配引脚 / GPIO 打不开 / 等不到启动日志）就把第一次的结果原样返回；
        复位后的新结果放在 again，第一次的留在 again.previous，两次都不丢。
        """
        reset = self.reset
        if reset is None or not reset.available or not pipeline.has_problem(result.checkup):
            return result
        self._set_status(job, "复位板子…")
        before = self.serial_snapshot()
        if not reset.pulse():
            self.flash(reset.error or "复位没成功", AMBER, 6)
            return result
        booted = reset.wait_boot(self.serial_snapshot, before=before, timeout=self.RESET_WAIT_S,
                                 should_continue=lambda: self.alive(job))
        if not self.alive(job):
            return result
        if not booted:
            self.flash("复位后没等到启动日志，结果按现有内容给", AMBER, 6)
            log.warning("复位后没等到新的 [boot] 行")
            return result
        delay = self._recheck_delay()
        self._set_status(job, "等板子跑 %.0f 秒…" % delay)
        if not self._wait(job, delay):                 # 这期间 F06 才进 HardFault
            return result
        photo = self.repicture()
        if photo is None:
            self.flash("复查没拍到新照片：灯和屏幕这两项先别当真", AMBER, 6)
        self._set_status(job, "重新体检…")
        log.info("体检异常 → 已复位，等 %.1f 秒后重新体检", delay)
        again = pipeline.diagnose(self.client, self.kb, self.question, photo,
                                  serial_text=self.serial_full(),
                                  serial_info=self._serial_info(),
                                  on_stage=lambda stage: self._set_status(job, stage),
                                  history=self.session.context(),
                                  model=self.cfg["ee_model"],
                                  before_text=getattr(result.checkup, "text", ""))
        again.reset = True
        again.previous = result                        # 第一次的异常留在页面上，不被覆盖
        again.sent_jpeg = photo                        # 记录里存复查真正发出去的那张
        again.sent_serial = self.serial_full()
        self._mark_temporary(again, result)            # 复位后看着正常，也不能把刚出的事说没了
        return again

    def _mark_temporary(self, again, before):
        """复位后正常，结论也要写“暂时正常，复位前出现过 X”。

        复位后还有异常就别加这句：那是“故障仍然存在”，说成“暂时正常”反而是错的最严重的一种
        （F08 按键才触发，复位后当然看不到）。
        """
        if pipeline.has_problem(again.checkup):
            return
        checkup_before = getattr(before, "checkup", None)
        if checkup_before is None:
            return
        faults = [detail for _name, state, detail in getattr(checkup_before, "items", [])
                  if state == "异常"]
        if not faults:
            return
        note = "暂时正常，复位前出现过异常（%s）。" % "；".join(faults[:2])
        answer = again.answer
        if answer is not None and "复位前" not in answer.conclusion and "暂时" not in answer.conclusion:
            answer.conclusion = note + answer.conclusion
        if answer is not None and "复位前" not in answer.oral and "暂时" not in answer.oral:
            answer.oral = "注意，" + note + (answer.oral or "")

    def _recheck_delay(self):
        """见到 [boot] 之后等多久才复查。"""
        try:
            value = float(self.cfg.get("ee_reset_recheck_s", self.RECHECK_DELAY_S))
        except (TypeError, ValueError):
            value = self.RECHECK_DELAY_S
        return max(0.0, value)

    def _wait(self, job, seconds):
        """分小段等，提问被取消时立刻返回 False。"""
        deadline = time.monotonic() + max(0.0, float(seconds))
        while True:
            if not self.alive(job):
                return False
            left = deadline - time.monotonic()
            if left <= 0:
                return True
            time.sleep(min(0.2, left))

    def repicture(self):
        """重新拍一张；拍不到返回 None。

        宁可让这次复查不判灯和屏幕，也不拿复位前的旧照片充数——那等于用旧画面给新状态作证。
        """
        try:
            if self.using_test_image():
                with open(self.auto_image, "rb") as f:
                    return f.read()
            if not self.open_camera():
                return None
            try:
                if not self.wait_ready_frame():
                    log.warning("复查拍照：相机没出图，这次不判灯和屏幕")
                    return None
                img = self.last_img
                if img is None:
                    return None
                try:
                    self.photo = img.copy()            # 回答页缩略图也换成复位后的
                except Exception:
                    self.photo = None
                return img.to_jpeg(int(self.cfg["jpeg_quality"])).to_bytes()
            finally:
                self.close_camera()
        except Exception as exc:
            log.warning("复查拍照失败: %s", exc)
            return None

    def serial_snapshot(self):
        """串口末尾一段；没接串口或串口打不开时返回空串，不影响提问。"""
        probe = self.serial
        if probe is None:
            return ""
        try:
            return probe.snapshot()
        except Exception as exc:
            log.warning("读串口快照失败: %s", exc)
            return ""

    def serial_full(self):
        """完整缓冲：体检要看启动日志，发给模型的那一段由 pipeline 截断。"""
        probe = self.serial
        if probe is None:
            return ""
        try:
            return probe.full_snapshot()
        except Exception as exc:
            log.warning("读串口快照失败: %s", exc)
            return ""

    def _serial_info(self):
        """串口探针的状态；没启用串口返回 None，体检据此区分“未启用”和“没收到数据”。"""
        probe = self.serial
        if probe is None:
            return None
        try:
            return probe.info()
        except Exception as exc:
            log.warning("读串口状态失败: %s", exc)
            return {}

    def serial_hint(self):
        """串口没读到内容时给界面的提示；正常、或没启用串口时返回空串。"""
        probe = self.serial
        if probe is None:
            return ""
        try:
            info = probe.info()
        except Exception:
            return ""
        if info.get("ok"):
            return ""
        return info.get("error") or "未读到串口：检查目标板 TX→相机 RX、两边共地"

    def watch_serial(self):
        """主动发现：不等提问，每隔一会儿看一眼串口最后一段，有异常就在预览页提示。"""
        probe = self.serial
        if probe is None:
            return ""
        now = time.monotonic()
        if now - self.watch_at < WATCH_INTERVAL_S:
            return ""
        self.watch_at = now
        try:
            seen = (probe.info() or {}).get("bytes")
            if seen is not None:
                if seen == self.watch_bytes:      # 没有新数据：缓冲里的旧线索不能再念一遍
                    return ""
                self.watch_bytes = seen
            message = self.watcher.check(probe.full_snapshot())
        except Exception as exc:
            log.warning("主动发现读串口失败: %s", exc)
            return ""
        if message:
            self.flash(message, AMBER, 8)
            self.announce(message)             # 光弹一行字看不出“它主动提醒你”，得念出来
            log.info("主动发现: %s", message)
        return message

    def _save_record(self, result, jpeg, serial_text):
        """把这次提问存到 data/records/<时间戳>/；写失败要在界面上说，不能悄悄丢证据。"""
        try:
            info = self._serial_info() or {}
            directory = records.new_dir(self.data_dir, tag="board")
            reset = bool(getattr(result, "reset", False))
            # 复查那一轮实际发出去的照片和串口可能为空（没拍到、没读到），不能拿复位前的充数：
            # 记录里存一张模型没看过的图，回放的人会把它当成复查的证据。
            saved = records.save(directory, self.question, result,
                                 jpeg=getattr(result, "sent_jpeg", None) if reset else jpeg,
                                 serial_text=(getattr(result, "sent_serial", "") if reset else serial_text),
                                 use_kb=result.intent != "checkup", baud=info.get("baud"),
                                 baud_switched=info.get("switched", False),
                                 serial_ok=info.get("ok", True),
                                 extra=self._checkup_extra(result))
            if not saved:
                self.flash("未保存：记录写盘失败，这次问答不能回放", RED, 6)
        except Exception as exc:
            log.warning("记录保存失败: %s", exc)
            self.flash("未保存：记录写盘失败，这次问答不能回放", RED, 6)

    def _checkup_extra(self, result):
        """体检记录里把复位前后两次结果都写上：只留复位后的，F08 这种按键才触发的故障就没了。"""
        if result.intent != "checkup" or result.checkup is None:
            return None

        def rows(checkup):
            if checkup is None:
                return []
            return [{"name": n, "state": s, "detail": d} for n, s, d in getattr(checkup, "items", [])]

        return {"checkup_reset": bool(getattr(result, "reset", False)),
                "checkup_before": rows(getattr(getattr(result, "previous", None), "checkup", None)),
                "checkup_after": rows(result.checkup)}

    def _speak(self, job, text):
        self._stream_tts(text, lambda: self.alive(job))

    def _stream_tts(self, text, ok):
        """把一段话念出来；ok() 返回 False 就停下（这次提问已作废 / 要开始新的播报）。"""
        for attempt in range(2):                     # TTS 偶发 400，重试一次
            parser = WavStreamParser()
            sink = AplaySink(volume=int(self.cfg["volume"]))
            with self.sink_lock:
                self.sink = sink
            try:
                for chunk in self.client.tts_wav_stream(text, self.cfg["tts_model"], self.cfg["tts_voice"]):
                    if not ok():
                        return
                    pcm = parser.feed(chunk)
                    if pcm:
                        sink.write(pcm, parser.rate)
                tail = parser.flush()
                if tail and ok():
                    sink.write(tail, parser.rate)
                if ok() and sink.playing():
                    sink.close()                     # 等 aplay 把尾巴放完；被 stop() 时这里会被打断
                return
            except MapError as exc:
                if attempt or exc.status in (401, 404):
                    log.warning("语音合成失败: %s", exc)
                    return
                time.sleep(0.8)
            finally:
                sink.stop()
                with self.sink_lock:
                    if self.sink is sink:
                        self.sink = None

    def announce(self, text):
        """主动发现的语音提示：后台念一句，不改界面状态；正在提问/回答/播报时不插嘴。

        只在预览页弹一行字，演示里看不出“它主动提醒你”，所以这段要出声。
        """
        if not text or not self.cfg.get("speak", True):
            return False
        if self.busy or self.state == "listen" or self.announcing:
            return False
        self.announcing = True
        thread = threading.Thread(target=self._announce, args=(text,), name="ee-announce", daemon=True)
        self.announce_thread = thread
        thread.start()
        return True

    def _announce(self, text):
        try:
            self._stream_tts(text, lambda: not self.busy and self.state != "listen")
        except Exception as exc:
            log.warning("主动播报失败: %s", exc)
        finally:
            self.announcing = False

    def stop_announce(self):
        """停掉主动提示的播报：开始录音前必须先停，不然麦克风会把它自己的声音录进去。"""
        with self.sink_lock:
            sink = self.sink
            if sink is not None:
                sink.stop()
        thread = self.announce_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.3)
        self.announcing = False

    def _make_notes(self, job):
        try:
            text = self.client.complete(self.cfg["ee_model"], memory.notes_messages(self.session.transcript()), max_tokens=900)
            if not self.alive(job):
                return
            blocks = memory.parse_notes(text)
            path = memory.save_notes(memory.to_markdown(blocks, time.time()), self.data_dir)
            self.note_blocks, self.note_path = blocks, path
            self.state, self.page = "notes", 0
            log.info("笔记已保存: %s", self.note_path)
        except Exception as exc:
            log.exception("笔记生成失败")
            if self.alive(job):
                self.flash("笔记生成失败", RED)
                self._fail(f"笔记生成失败：{str(exc)[:60]}", job)

    # ------------------------------------------------------------ 绘制
    def flash(self, message, color=FG, seconds=4):
        self.notice, self.notice_color, self.notice_until = message, color, time.monotonic() + seconds

    def header(self, right="", color=MUTED):
        ui = self.ui
        ui.text(12, 9, "EmbedEye 嵌入式实验助教", FG, 0.85)
        if right:
            ui.text(self.w - 12 - ui.text_width(right, 0.7), 12, right, color, 0.7)

    def asr_caption(self):
        if self.asr.ready:
            return "语音就绪", MUTED
        return ("语音不可用", RED) if self.asr.error else ("语音加载中…", AMBER)

    def draw_preview(self, listening=False):
        ui, (x, y, w, h) = self.ui, self.area
        ui.clear()
        self.header(*self.asr_caption())
        ui.canvas.draw_rect(x, y, w, h, rgb((0, 0, 0)), thickness=-1)
        if self.last_img is not None:
            if self.fresh:
                try:
                    self.small = self._shrink(self.last_img, x, y, w, h)
                except Exception:
                    self.small = (self.last_img, x, y)
                self.fresh = False
            if self.small:
                ui.canvas.draw_image(self.small[1], self.small[2], self.small[0])
        else:
            ui.centered(y + h // 2 - 12, "正在打开摄像头…", MUTED, 0.9)
        if listening:
            pad, bh = 14, 76
            bw = w - pad * 2
            ui.canvas.draw_rect(pad, y + pad, bw, bh, rgb((0, 0, 0)), thickness=-1)
            ui.canvas.draw_rect(pad, y + pad, bw, bh, rgb(ACCENT), thickness=2)
            ui.text(pad + 12, y + pad + 10, "正在听…说完后停顿一下", FG, 0.9)
            level = self.listener.level if self.listener else 0.0
            ui.canvas.draw_rect(pad + 12, y + pad + 48, bw - 24, 10, rgb(MUTED), thickness=-1)
            ui.canvas.draw_rect(pad + 12, y + pad + 48, max(4, int(level * (bw - 24))), 10, rgb(ACCENT), thickness=-1)
        else:
            self.draw_notice()
            for chip in self.chips:
                ui.button(chip, color=(58, 70, 92))
            if self.btn_probe is not None:
                ui.button(self.btn_probe, color=(96, 78, 40))
                ui.button(self.btn_logic, color=(44, 92, 104))
        self.draw_bar("结束" if listening else "提问", AMBER if listening else ACCENT, notes=not listening)
        ui.show()                                   # 画布推到屏幕（漏掉这一行就是黑屏）

    def draw_notice(self):
        ui = self.ui
        y = self.chip_row_y - NOTICE_H + 8
        if self.notice and time.monotonic() < self.notice_until:
            ui.paragraph(12, y, self.w - 24, self.notice, self.notice_color, 0.78)
        elif not self.client.key:
            ui.paragraph(12, y, self.w - 24, "未配置 MAP API Key：只能预览，提问后会提示。", RED, 0.78)
        elif self.serial_hint():
            ui.paragraph(12, y, self.w - 24, self.serial_hint(), AMBER, 0.78)
        elif self.probe_note():
            ui.paragraph(12, y, self.w - 24, self.probe_note(), AMBER, 0.7)
        elif self.probe is not None:
            # 探针是可用的：把接线说清楚，学生不会去接 B18/B20/B21
            ui.paragraph(12, y, self.w - 24,
                         "波形／串口分析：接线 PA9 经 1 kΩ → B19，两边共地，只用 3.3 V；"
                         "B18/B20/B21 是相机输出脚，别接。", MUTED, 0.7)
        else:
            ui.paragraph(12, y, self.w - 24, "点「提问」说出问题，说完停顿一下自动结束；或点下面的快捷提问。", MUTED, 0.78)

    def notice_active(self):
        return bool(self.notice) and time.monotonic() < self.notice_until

    def draw_notice_strip(self, y):
        """结果页上的提示条，返回它占掉的高度。

        预览页有专门的提示区，回答/笔记页没有：复位没成功、复查没拍到新照片、记录没存上
        这些话都是提问过程中 flash 出来的，不画出来用户一个字都看不到。
        """
        if not self.notice_active():
            return 0
        ui = self.ui
        ui.canvas.draw_rect(8, y, self.w - 16, 44, rgb((0, 0, 0)), thickness=-1)
        ui.canvas.draw_rect(8, y, self.w - 16, 44, rgb(self.notice_color), thickness=2)
        ui.paragraph(16, y + 4, self.w - 32, self.notice, self.notice_color, 0.68,
                     line_gap=4, max_lines=2)
        return 48

    def draw_bar(self, main_label, color=ACCENT, notes=False):
        ui = self.ui
        ui.canvas.draw_rect(0, self.h - ui.BAR_H, self.w, ui.BAR_H, rgb(BG), thickness=-1)
        ui.button(self.btn_main, main_label, color)
        if notes:
            label = f"笔记 {len(self.session.turns)}" if self.session.turns else "笔记"
            ui.button(self.btn_notes, label, (58, 70, 92))
        ui.button(self.btn_exit, color=(58, 70, 92))

    def probe_items(self):
        """探针结果页的文字（波形另画）：结论来自本地测量，模型最多补一段解释。"""
        summary = self.probe_summary or {}
        values = summary.get("values") or {}
        quality = summary.get("quality") or {}
        receiver = summary.get("receiver") or {}
        ok = summary.get("status") == "ok"
        items = [("问：" + (self.question or "测一下串口波特率"), MUTED, 0.72)]
        if summary.get("source") == "synthetic":
            items.append(("模拟数据：合成样本，不是硬件实测", AMBER, 0.78))
        if ok:
            items += [("发送实测", AMBER, 0.72),
                      ("%.1f Bd，每位 %.3f µs" % (values.get("baud_bd", 0.0),
                                                  values.get("bit_us", 0.0)), FG, 0.95),
                      ("测量质量", AMBER, 0.72),
                      ("有效帧 %d，坏帧 %d，用了 %d 块，拟合残差 %.3f 位"
                       % (quality.get("valid_frames", 0), quality.get("bad_frames", 0),
                          quality.get("blocks_used", 0), quality.get("residual_bits") or 0.0),
                       FG, 0.8)]
        else:
            items += [("未检查", AMBER, 0.8),
                      (summary.get("message") or "证据不足，这次不给数值", FG, 0.9)]
        if self.probe_stats:
            first = self.probe_stats[0]
            items += [("接线自检", AMBER, 0.72), (first.get("text", ""), FG, 0.8)]
        if receiver.get("known") and receiver.get("ok"):
            text = "%d Bd%s" % (receiver["baud"], "（自动切换过）" if receiver.get("switched") else "")
            if summary.get("match") is True:
                items += [("接收配置", AMBER, 0.72), (text + "，与实测一致", ACCENT, 0.9)]
            elif summary.get("match") is False:
                items += [("接收配置", AMBER, 0.72), (text + "，与实测不一致", RED, 0.9)]
            else:
                items += [("接收配置", AMBER, 0.72), (text, FG, 0.9)]
        else:
            items += [("接收配置", AMBER, 0.72),
                      ("未知（串口没读到内容），不判断是否匹配", MUTED, 0.8)]
        if summary.get("advice"):
            items += [("下一步", AMBER, 0.72), (summary["advice"], FG, 0.85)]
        if self.answer is not None:
            items += [("解读", AMBER, 0.72), (self.answer.conclusion, FG, 0.9)]
            items += [("· " + step, FG, 0.82) for step in list(self.answer.steps)[:4]]
        if self.probe_saved is False:
            items.append(("未保存：记录写盘失败，这次结果不能回放", RED, 0.8))
        elif self.probe_saved:
            path = self.probe_dir.replace("/maixapp/apps/embedeye/data/", "")
            items.append(("已存档：" + path, MUTED, 0.62))
        return items

    def result_items(self):
        """回答页/笔记页的内容：[(文字, 颜色, 字号倍数)]。"""
        if self.state == "notes":
            items = []
            for name, body in self.note_blocks:
                items.append((name, AMBER, 0.72))
                items += [(line.strip(" •-\t"), FG, 0.82) for line in body.split("\n") if line.strip(" •-\t")]
            return items
        if self.probe_summary is not None:          # 探针：本地测量卡片，不是模型回答
            return self.logic_items() if self.probe_kind == "logic" else self.probe_items()
        if self.busy and self.answer is None and not self.error:
            items = []
            if self.question:
                items += [("你的问题", AMBER, 0.72), (self.question, FG, 0.85)]
            items += [("处理中", AMBER, 0.72), (self.status or "请稍候…", FG, 0.85)]
            return items
        if self.error:
            return [("出了点问题", RED, 0.8), (self.error, FG, 0.85),
                    ("你的问题：" + self.question, MUTED, 0.75)] if self.question else [("出了点问题", RED, 0.8), (self.error, FG, 0.85)]
        a = self.answer
        if a is None:                              # 笔记失败等情况下可能没有回答，不能崩
            return [("没有可显示的内容", AMBER, 0.8), ("点「提问」再问一次", MUTED, 0.8)]
        if self.intent == "checkup" and a.causes:  # 体检：四项逐条配色，异常红、正常绿、待看图确认黄
            items = [("问：" + self.question, MUTED, 0.72)]
            before = None
            if self.last_result is not None and getattr(self.last_result, "reset", False):
                items.append(("已自动复位目标板，下面是复位前后两次体检", MUTED, 0.72))
                before = getattr(getattr(self.last_result, "previous", None), "checkup", None)
            items += [("总体结论", AMBER, 0.72), (a.conclusion, FG, 0.9)]
            if before is not None:                 # 复位会抹掉现场：第一次查到的异常也得留着
                items.append(("复位前（报了问题的那次）", AMBER, 0.72))
                for name, state, _detail in getattr(before, "items", []):
                    items.append(("· %s：%s" % (name, state), checkup_color(state), 0.8))
                items.append(("复位后（现在）", AMBER, 0.72))
            else:
                items.append(("体检结果", AMBER, 0.72))
            for cause in a.causes:
                items.append(("· " + cause, checkup_color(cause), 0.8))
            if a.steps:
                items += [("建议", AMBER, 0.72)] + [(f"{i}. {s}", FG, 0.82) for i, s in enumerate(a.steps, 1)]
            return items
        return ([("问：" + self.question, MUTED, 0.72), ("结论", AMBER, 0.72), (a.conclusion, FG, 0.9),
                 ("可能原因", AMBER, 0.72)] + [("· " + c, FG, 0.8) for c in a.causes] +
                [("检查步骤", AMBER, 0.72)] + [(f"{i}. {s}", FG, 0.85) for i, s in enumerate(a.steps, 1)])

    def draw_result(self, main_label, color=ACCENT, notes=False):
        ui = self.ui
        ui.clear()
        right = f"已记录 {len(self.session.turns)} 个问答" if self.session.turns else ""
        self.header(right)
        th = self.thumb_h()
        ui.canvas.draw_rect(0, HEADER_H, self.w, th, rgb((24, 30, 44)), thickness=-1)
        if self.state == "notes":
            ui.text(12, HEADER_H + 10, "学习笔记", AMBER, 0.9)
            ui.text(12, HEADER_H + 42, "已保存：" + self.note_path.replace("/maixapp/apps/embedeye/data/", ""), MUTED, 0.62)
        elif self.photo is not None:
            if self.photo_small is None:
                try:
                    self.photo_small = self._shrink(self.photo, 0, HEADER_H, self.w, th)
                except Exception:
                    self.photo_small = (self.photo, 0, HEADER_H)
            ui.canvas.draw_image(self.photo_small[1], self.photo_small[2], self.photo_small[0])
        elif self.busy:
            ui.centered(HEADER_H + th // 2 - 12, self.status or "请稍候…", AMBER, 0.95)

        x, w = 14, self.w - 28
        top = HEADER_H + th + 8
        top += self.draw_notice_strip(top)
        h = self.h - self.ui.BAR_H - 24 - top
        pages, lines, used = [], [], 0
        for text, color_, scale in self.result_items():
            for line in ui.wrap(text, w, scale):
                lh = int(22 * scale) + 7
                if used + lh > h and lines:
                    pages.append(lines)
                    lines, used = [], 0
                lines.append((line, color_, scale))
                used += lh
        pages.append(lines)
        self.page = max(0, min(self.page, len(pages) - 1))
        y = top
        for line, color_, scale in pages[self.page]:
            ui.text(x, y, line, color_, scale)
            y += int(22 * scale) + 7
        foot = f"第 {self.page + 1}/{len(pages)} 页 · 点文字翻页" if len(pages) > 1 else "点文字翻页"
        ui.text(12, self.h - self.ui.BAR_H - 20, foot, MUTED, 0.65)
        self.draw_bar(main_label, color, notes)
        ui.show()                                   # 画布推到屏幕

    # ------------------------------------------------------------ 探针结果页
    def wave_caption(self):
        """波形的横轴说明：覆盖时长、每位宽、校准采样率都由实测值算，不写常数。"""
        runs = self.probe_wave or []
        rate = probe_mod.sample_rate_of(self.probe_calibration)
        if not runs:
            return "没有波形：这次没采到可用数据"
        total = sum(item[1] for item in runs)
        if not rate:
            return "未校准：只画形状，横轴不能标时间（共 %d 点）" % total
        span_ms = 1000.0 * total / rate
        text = "横轴 0–%.2f ms · 覆盖 %.2f ms · 校准 %.3f MS/s" % (span_ms, span_ms, rate / 1e6)
        values = (self.probe_summary or {}).get("values") or {}
        if values.get("bit_us"):
            text += " · 每位 %.3f µs" % values["bit_us"]
        return text

    def draw_waveform(self, x, y, w, h):
        """数字阶梯波形：高低电平各画一条横线，跳变处画竖线；窄脉冲画成亮线不丢。"""
        ui = self.ui
        ui.canvas.draw_rect(x, y, w, h, rgb((0, 0, 0)), thickness=-1)
        runs = self.probe_wave or []
        total = sum(item[1] for item in runs)
        if not runs or not total:
            ui.centered(y + h // 2 - 10, "没有波形（未检查）", MUTED, 0.8)
            return
        high_y, low_y = y + 8, y + h - 12
        scale = (w - 4) / float(total)
        position, previous = 0.0, None
        for level, samples, glitch in runs:
            left = x + 2 + int(position * scale)
            right = x + 2 + int((position + samples) * scale)
            top = high_y if level else low_y
            ui.canvas.draw_rect(left, top, max(1, right - left), 3,
                                rgb(ACCENT if level else (96, 146, 196)), thickness=-1)
            if previous is not None and previous != level:   # 跳变：补一根竖线，看起来才像阶梯
                ui.canvas.draw_rect(left, high_y, 1, low_y - high_y + 3, rgb(MUTED), thickness=-1)
            if glitch:                                       # 降采样时被压窄的脉冲：标出来
                ui.canvas.draw_rect(left, high_y, 1, low_y - high_y + 3, rgb(AMBER), thickness=-1)
            previous = level
            position += samples

    def _draw_paged(self, items, top, height):
        """把条目按行宽折行、按高度分页，画当前页；返回总页数。"""
        ui, x, w = self.ui, 8, self.w - 16
        pages, lines, used = [], [], 0
        for text, color_, scale in items:
            for line in ui.wrap(text, w - 4, scale):
                line_h = int(22 * scale) + 7
                if used + line_h > height and lines:
                    pages.append(lines)
                    lines, used = [], 0
                lines.append((line, color_, scale))
                used += line_h
        pages.append(lines)
        self.page = max(0, min(self.page, len(pages) - 1))
        y = top
        for line, color_, scale in pages[self.page]:
            ui.text(x, y, line, color_, scale)
            y += int(22 * scale) + 7
        foot = (f"第 {self.page + 1}/{len(pages)} 页 · 点文字翻页" if len(pages) > 1
                else "点文字翻页")
        ui.text(12, self.h - ui.BAR_H - 20, foot, MUTED, 0.65)
        return len(pages)

    def draw_probe_card(self, main_label="再问", color=ACCENT):
        ui = self.ui
        ui.clear()
        summary = self.probe_summary or {}
        ok = summary.get("status") == "ok"
        self.header("波形 · " + ("本地实测" if ok else "未检查"),
                    ACCENT if ok else AMBER)
        x, w = 8, self.w - 16
        wave_h = int(min(126, self.h * 0.2))
        top = HEADER_H + 4
        self.draw_waveform(x, top, w, wave_h)
        ui.text(x + 2, top + wave_h + 3, self.wave_caption(), MUTED, 0.6)
        text_top = top + wave_h + 26
        text_top += self.draw_notice_strip(text_top)
        self._draw_paged(self.result_items(), text_top,
                         self.h - ui.BAR_H - 24 - text_top)
        self.draw_bar(main_label, color, notes=True)
        ui.show()

    def logic_items(self):
        """串口分析页：这一路采了多少、每块解出几帧、解出的字节长什么样。"""
        summary = self.probe_summary or {}
        values = summary.get("values") or {}
        calibration = self.probe_calibration or {}
        rate = probe_mod.sample_rate_of(calibration)
        samples = sum(int(block.get("samples") or 0) for block in self.probe_blocks)
        items = [("单路数字输入 B19 ← PA9，3.3 V，8-N-1", MUTED, 0.72)]
        if summary.get("source") == "synthetic":
            items.append(("模拟数据：合成样本，不是硬件实测", AMBER, 0.78))
        if rate:
            items.append(("采样 %.3f MS/s（校准 %s）· %.1f ms · %d 点"
                          % (rate / 1e6, calibration.get("id", "?"),
                             1000.0 * samples / rate, samples), FG, 0.8))
        else:
            items.append(("没有可用校准：只显示采样块，不给数值和位宽", AMBER, 0.8))
        for position, block in enumerate(self.probe_blocks):
            index = block.get("index")
            selfcheck = (self.probe_stats[position]
                         if position < len(self.probe_stats) else {})
            line = "块 %s：%s" % (index, selfcheck.get("text", "—"))
            if block.get("status") == "ok":
                line += " · %d 帧好/%d 帧坏 · 位宽 %.2f 点" % (
                    block["valid_frames"], block["bad_frames"],
                    block["samples_per_bit"] or 0.0)
                items.append((line, FG, 0.72))
            else:
                items.append((line, MUTED, 0.72))
        decoded = [(block.get("index"), probe_mod.preview_text(block.get("frames"), 96))
                   for block in self.probe_blocks if block.get("frames")]
        if decoded:
            items.append(("解出的字节（本地显示，不上传模型）", AMBER, 0.72))
            for index, text in decoded[:2]:
                items.append(("块 %s：%s" % (index, text), FG, 0.72))
        if summary.get("status") == "ok":
            items.append(("发送实测 %.1f Bd（每位 %.3f µs）"
                          % (values.get("baud_bd", 0.0), values.get("bit_us", 0.0)), ACCENT, 0.9))
        else:
            items.append(("未检查：%s" % (summary.get("message") or "证据不足"), AMBER, 0.85))
        receiver = summary.get("receiver") or {}
        if receiver.get("known") and receiver.get("ok"):
            items.append(("接收配置 %d Bd%s" % (receiver["baud"],
                                            "（自动切换过）" if receiver.get("switched") else ""),
                          FG, 0.8))
        else:
            items.append(("接收配置未知（串口没读到内容）", MUTED, 0.8))
        items.append(("多路解码、PWM、ADC 没有接入：这一版只有一路数字输入。", MUTED, 0.7))
        if self.probe_saved is False:
            items.append(("未保存：记录写盘失败，这次结果不能回放", RED, 0.8))
        elif self.probe_saved:
            items.append(("已存档：" + self.probe_dir.replace(
                "/maixapp/apps/embedeye/data/", ""), MUTED, 0.62))
        return items

    def draw_logic_card(self, main_label="再问", color=ACCENT):
        """串口分析页：上面一条缩略波形，下面逐块统计和解出的字节。"""
        ui = self.ui
        ui.clear()
        summary = self.probe_summary or {}
        ok = summary.get("status") == "ok"
        self.header("串口分析 · 单路", ACCENT if ok else AMBER)
        x, w = 8, self.w - 16
        strip_h = int(min(76, self.h * 0.13))
        top = HEADER_H + 4
        self.draw_waveform(x, top, w, strip_h)
        ui.text(x + 2, top + strip_h + 2, self.wave_caption(), MUTED, 0.58)
        text_top = top + strip_h + 22
        text_top += self.draw_notice_strip(text_top)
        self._draw_paged(self.logic_items(), text_top,
                         self.h - ui.BAR_H - 24 - text_top)
        self.draw_bar(main_label, color, notes=True)
        ui.show()

    # ------------------------------------------------------------ 状态切换
    def to_preview(self):
        if os.environ.get("PINEACAM_EE_TRACE"):
            import traceback
            log.info("TRACE to_preview <- %s", " <- ".join(f"{f.name}:{f.lineno}" for f in traceback.extract_stack()[-4:-1]))
        self.stop_worker()
        self.error, self.answer = "", None
        self._clear_probe_result()
        self.state = "preview"
        self.preview_since = time.monotonic()
        self.page = 0
        if self.cam is None and not self.using_test_image():
            if not self.open_camera():
                self.flash("摄像头打不开：先退出其他用摄像头的应用", RED)

    def begin_question(self, preset=None, pcm=None):
        jpeg = None
        self.photo, self.photo_small = None, None
        self._clear_probe_result()                 # 新的请求：上一次的测量值立刻作废
        self.stop_announce()                       # 别再念主动提示，万一录音会把自己的声音录进去
        if self.using_test_image():
            with open(self.auto_image, "rb") as f:
                jpeg = f.read()
        else:
            if self.cam is None:
                self._aborted("正在打开摄像头，请稍等一下再点")
                self.open_camera()
                return
            if not self.wait_ready_frame():        # 刚打开时还没出图，要循环等
                self._aborted("还没拿到画面，稍等一下再试")
                return
            jpeg = self.last_img.to_jpeg(int(self.cfg["jpeg_quality"])).to_bytes()
            try:
                self.photo = self.last_img.copy()       # 定格；摄像头关闭后原缓冲会被回收
            except Exception:
                self.photo = None
            self.close_camera()
        self.state, self.status, self.page = "think", "识别中…" if preset is None else "分析中…", 0
        self.start_worker(self._ask, pcm, jpeg, preset)   # 录音必须随提问一起送进识别

    def _aborted(self, message, color=RED):
        self.state = "preview"                     # 不能停在“正在听”/“处理中”
        self.flash(message, color)
        self.preview_since = time.monotonic()      # 自动提问：等下一个周期再试，绝不空转

    def on_main(self):
        if self.busy:                                   # 思考/播报中：取消并回到预览
            self.to_preview()
        elif self.state == "listen":
            if self.listener is not None:
                self.listener.stop()
        elif self.state == "preview":
            if not self.asr.ready:
                self.flash(self.asr.error or "语音引擎还在加载，先用下面的快捷提问", AMBER)
                return
            self.stop_announce()                        # 自己的声音会被录进去，先停
            beep(duration=0.07, freq=1320, volume=40)   # 先响再录，避免提示音被当成说话声
            time.sleep(0.25)
            self.listener = Listener(mic_volume=int(self.cfg["ee_mic_volume"]))
            self.listener.start()
            self.state = "listen"
        else:
            self.to_preview()

    def on_notes(self):
        if self.busy or self.state == "listen":
            return
        if self.session.is_empty():
            self.flash("还没有问答记录，先问一个问题", AMBER)
            return
        self.close_camera()
        self.state, self.status, self.page = "think", "整理笔记中…", 0
        self.start_worker(self._make_notes)

    def on_listen_finished(self):
        l, self.listener = self.listener, None
        log.info("录音结束 state=%s 音频=%.1fs %s", l.state, len(l.pcm) / 32000.0, l.error or "")
        if l.state == "done":
            threading.Thread(target=beep, kwargs={"duration": 0.07, "freq": 880, "volume": 40}, daemon=True).start()
            self.begin_question(pcm=l.pcm)
        else:
            if l.state == "empty":
                self.flash("没听到声音，点「提问」后再说一次", AMBER)
            else:
                self.flash(l.error or "录音失败", RED)
            self.state = "preview"

    # ------------------------------------------------------------ 主循环
    def run(self):
        try:
            with busy_guard():
                self._loop()
        finally:
            try:
                self.stop_worker()
                if self.listener is not None:
                    self.listener.stop()
                if self.serial is not None:
                    self.serial.stop()
                release = getattr(self.reset, "release", None)
                if release is not None:
                    release()                   # 复位脚放回低电平，别把目标板一直按在复位里
                self.close_camera()
                self.asr.close()
                self.ui.close()
            finally:
                if clear_busy():
                    resume_updater()

    def _loop(self):
        ui = self.ui
        self.to_preview()
        shown = None                                   # 回答页/笔记页上次绘制的内容指纹
        beat = time.monotonic()                        # 心跳：每 15s 报一次运行状态，排查“界面没反应”
        while not app.need_exit():
            try:
                if self.state == "preview":
                    ui.buttons = [self.btn_main, self.btn_notes, self.btn_exit] + self.chips
                    if self.btn_probe is not None:
                        ui.buttons.extend([self.btn_probe, self.btn_logic])
                elif self.state == "listen":
                    ui.buttons = [self.btn_main, self.btn_exit]
                else:
                    ui.buttons = [self.btn_main, self.btn_exit, self.page_btn]
                    if self.state == "answer" and not self.busy:
                        ui.buttons.insert(1, self.btn_notes)
                bid = ui.poll()
                if bid == "exit":
                    break
                if bid == "main":
                    self.on_main()
                elif bid == "probe":
                    self.on_probe("scope")
                elif bid == "logic":
                    self.on_probe("logic")
                elif bid == "notes":
                    self.on_notes()
                elif bid == "page":
                    self.page += 1
                elif bid and bid.startswith("chip:") and self.state == "preview" and not self.busy:
                    self.begin_question(CHIPS[int(bid[5:])][1])

                if self.state == "preview":
                    self.read_frame()
                    self.watch_serial()                    # 主动发现：板子出问题时自己冒一行提示
                    if self.cam is None and not self.using_test_image():
                        time.sleep(0.5)
                        self.open_camera()                 # 摄像头掉线（读帧异常后）：自动重开
                    if self.auto_questions and time.monotonic() - self.preview_since >= self.auto_delay:
                        q = self.auto_questions[self.auto_index % len(self.auto_questions)]
                        self.auto_index += 1
                        log.info("自动提问: %s", q)
                        self.begin_question(q)
                        continue
                    self.draw_preview()
                elif self.state == "listen":
                    self.read_frame()
                    if self.listener is not None and self.listener.finished.is_set():
                        self.on_listen_finished()
                        continue
                    self.draw_preview(listening=True)
                elif self.state == "think":
                    self.draw_result("取消", AMBER)
                elif self.state == "answer":
                    if self.busy:
                        self.draw_result("停止", AMBER)
                    else:
                        if self.auto_questions and not self.error:
                            if self.auto_notes and not self.notes_done and self.auto_index >= len(self.auto_questions) \
                                    and time.monotonic() - self.done_at >= AUTO_RETURN_S:
                                self.notes_done = True
                                self.on_notes()
                                continue
                            if time.monotonic() - self.done_at >= AUTO_RETURN_S:
                                self.to_preview()
                                continue
                        # notice_active 进指纹：提示条过期时得重画一次把它撤掉
                        fingerprint = (self.page, self.error, id(self.answer),
                                       len(self.session.turns), self.probe_kind,
                                       self.notice_active())
                        if fingerprint != shown:
                            shown = fingerprint
                            if self.probe_summary is not None:
                                ok = self.probe_summary.get("status") == "ok"
                                color = ACCENT if ok else AMBER
                                if self.probe_kind == "logic":
                                    self.draw_logic_card("再问", color)
                                else:
                                    self.draw_probe_card("再问", color)
                            else:
                                self.draw_result("再问", RED if self.error else ACCENT, notes=True)
                elif self.state == "notes":
                    fingerprint = (self.page, self.note_path, self.notice_active())
                    if fingerprint != shown:
                        shown = fingerprint
                        self.draw_result("返回", ACCENT)
            except Exception:
                # 一帧出错不能让应用退出：板子上一次偶发异常就是整个应用重启
                log.exception("主循环这一帧出错，状态=%s", self.state)
            if time.monotonic() - beat >= 15:
                log.info("心跳：状态=%s 摄像头=%s 15秒出帧=%d ASR就绪=%s busy=%s", self.state,
                         self.cam is not None, self.frames, self.asr.ready, self.busy)
                beat, self.frames = time.monotonic(), 0
            time.sleep(0.03)
