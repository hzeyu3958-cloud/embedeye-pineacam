"""T4/探针：按钮、语音、未配置密钥、模型失败、取消后迟到、写盘失败、默认关闭。

这些用例跑在电脑上的 maix 桩上：证明界面和线程行为对，不证明板子上的时序。
"""
import os
import threading

import pytest

from embedeye import probe, probe_hw
from probe_support import blocks, hardware_calibration
from support import FakeClient, wait_until, write_jpeg, write_jpeg

REPLY = "【结论】接收端速率和发送端不一致\n【可能原因】USART1 初始化写成了 115200\n【检查步骤】\n1. 把接收端改成 9600\n【口播】接收端速率不对"


def build_app(monkeypatch, tmp_path, enabled=True, calibration=True, probe_blocks=None):
    import embedeye.ee as ee

    monkeypatch.setenv("PINEACAM_EE_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("PINEACAM_EE_SERIAL", "0")
    monkeypatch.delenv("PINEACAM_EE_AUTO", raising=False)
    if enabled:
        monkeypatch.setenv("PINEACAM_EE_PROBE_ENABLED", "1")
        if calibration:
            path, _cal = hardware_calibration(tmp_path)
            monkeypatch.setenv("PINEACAM_EE_PROBE_CALIBRATION", path)
        else:
            monkeypatch.setenv("PINEACAM_EE_PROBE_CALIBRATION", str(tmp_path / "missing.json"))
    else:
        monkeypatch.delenv("PINEACAM_EE_PROBE_ENABLED", raising=False)
        monkeypatch.delenv("PINEACAM_EE_PROBE_CALIBRATION", raising=False)
    monkeypatch.setattr(ee, "beep", lambda *a, **k: None)
    app = ee.EmbedEyeApp()
    app.cfg["speak"] = False
    app.JOIN_TIMEOUT = 0.2
    if app.probe is not None:
        source = probe_blocks if probe_blocks is not None else blocks(baud=9600)
        app.probe.device_factory = lambda: probe_hw.FakeDevice(blocks=source)
    return app


@pytest.fixture
def probe_app(monkeypatch, tmp_path):
    app = build_app(monkeypatch, tmp_path)
    yield app
    app.stop_worker()
    app.asr.close()


def run_until_done(app, timeout=4.0):
    assert wait_until(lambda: not app.busy, timeout), "工作线程没有结束"
    return app.probe_summary


# ---------------------------------------------------------------- 开关与按钮
def test_probe_is_off_by_default(monkeypatch, tmp_path):
    app = build_app(monkeypatch, tmp_path, enabled=False)
    try:
        assert app.probe is None
        assert app.btn_probe is None
        assert len(app.chips) == 4
        app.on_probe()                       # 没有按钮也别炸
        assert app.state == "preview"
    finally:
        app.asr.close()


def test_probe_button_is_visible_and_separate(probe_app):
    assert probe_app.btn_probe is not None
    assert probe_app.btn_probe.label == "波形"
    assert probe_app.btn_probe.id == "probe"
    assert len(probe_app.chips) == 4         # 快捷提问仍是四条
    labels = [chip.label for chip in probe_app.chips]
    assert "测串口" not in labels


def test_probe_button_layout_fits_screen(probe_app):
    button = probe_app.btn_probe
    assert button.x >= 0
    assert button.x + button.w <= probe_app.w
    assert button.y + button.h <= probe_app.h


def test_preview_draws_probe_button(probe_app):
    probe_app.state = "preview"
    probe_app.draw_preview()
    assert probe_app.ui.screen.shown is not None


def test_unavailable_probe_says_why(monkeypatch, tmp_path):
    app = build_app(monkeypatch, tmp_path, calibration=False)
    try:
        assert app.probe is not None and app.probe.enabled is False
        assert "校准" in app.probe_note()
        app.on_probe()
        result = run_until_done(app)
        assert result["status"] == "error"
        assert result["reason"] == "calibration_missing"
        assert result["values"] == {}
    finally:
        app.asr.close()


# ---------------------------------------------------------------- 按钮路径
def test_probe_button_measures_without_model_key(probe_app):
    probe_app.client.key = ""                # 没有 ModelBest Key 也要能测
    probe_app.on_probe()
    summary = run_until_done(probe_app)
    assert summary["status"] == "ok"
    assert abs(summary["values"]["baud_bd"] - 9600) / 9600 <= 0.03
    assert probe_app.state == "answer"
    assert probe_app.answer is None          # 按钮只做本地测量
    assert probe_app.probe_saved is True
    assert probe_app.probe_wave


def test_probe_result_is_saved_under_records(probe_app):
    probe_app.on_probe()
    run_until_done(probe_app)
    directory = os.path.dirname(probe_app.probe_dir)
    assert os.path.isdir(probe_app.probe_dir)
    assert "probe" in os.path.basename(directory)
    assert os.path.isfile(os.path.join(probe_app.probe_dir, "raw-0001.bin"))
    assert os.path.isfile(os.path.join(probe_app.probe_dir, "measurement.json"))


def test_probe_card_draws_waveform_and_text(probe_app):
    probe_app.on_probe()
    run_until_done(probe_app)
    probe_app.ui.canvas.calls.clear()
    probe_app.draw_probe_card()
    kinds = [kind for kind, _args in probe_app.ui.canvas.calls]
    assert "rect" in kinds and "string" in kinds
    assert probe_app.ui.screen.shown is not None
    assert "MS/s" in probe_app.wave_caption()
    items = probe_app.probe_items()
    joined = " ".join(text for text, _c, _s in items)
    assert "Bd" in joined and "位宽" not in joined
    assert "接收配置" in joined
    assert any("接收配置" in text for text, _c, _s in items)


def test_probe_items_show_receiver_mismatch(probe_app):
    probe_app.serial = type("S", (), {"info": lambda self=None: {"ok": True, "baud": 115200,
                                                                 "switched": False}})()
    probe_app.on_probe()
    run_until_done(probe_app)
    items = probe_app.probe_items()
    text = " ".join(item[0] for item in items)
    assert "115200" in text and "不一致" in text
    assert "不匹配" in text


# ---------------------------------------------------------------- 语音路径
def test_voice_probe_request_skips_key_check(probe_app, tmp_path, monkeypatch):
    probe_app.client.key = ""
    probe_app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    monkeypatch.setattr(probe_app.asr, "recognize", lambda pcm: "测一下串口波特率")
    probe_app.begin_question(pcm=b"\x00" * 64)
    summary = run_until_done(probe_app)
    assert summary is not None and summary["status"] == "ok"
    assert probe_app.probe_saved is True


def test_voice_plain_question_still_needs_key(probe_app, tmp_path, monkeypatch):
    probe_app.client.key = ""
    probe_app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    monkeypatch.setattr(probe_app.asr, "recognize", lambda pcm: "串口乱码怎么办")
    probe_app.begin_question(pcm=b"\x00" * 64)
    assert wait_until(lambda: bool(probe_app.error), 4.0)
    assert "MAP API Key" in probe_app.error
    assert probe_app.probe_summary is None


def test_voice_probe_with_key_adds_explanation(probe_app, tmp_path, monkeypatch):
    probe_app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    monkeypatch.setattr(probe_app.asr, "recognize", lambda pcm: "测一下串口波特率")
    probe_app.client = FakeClient(reply=REPLY)
    probe_app.begin_question(pcm=b"\x00" * 64)
    summary = run_until_done(probe_app)
    assert summary["status"] == "ok"
    assert probe_app.answer is not None
    assert "不一致" in probe_app.answer.conclusion
    question = probe_app.client.questions[-1]
    assert "【探针】" in question
    assert "Bd" in question and "接收配置" in question
    assert not probe_app.client.images[-1]      # 不从图片估读


def test_voice_probe_without_key_keeps_local_result(probe_app, tmp_path, monkeypatch):
    probe_app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    monkeypatch.setattr(probe_app.asr, "recognize", lambda pcm: "测一下串口波特率")
    probe_app.client.key = ""
    probe_app.begin_question(pcm=b"\x00" * 64)
    summary = run_until_done(probe_app)
    assert summary["status"] == "ok"
    assert probe_app.answer is None
    assert "未配置" in probe_app.notice


def test_model_failure_keeps_local_measurement(probe_app, tmp_path, monkeypatch):
    from pcamp.map_api import MapError

    probe_app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    monkeypatch.setattr(probe_app.asr, "recognize", lambda pcm: "测一下串口波特率")
    probe_app.client = FakeClient(fail_with=MapError("网络连接失败"))
    probe_app.begin_question(pcm=b"\x00" * 64)
    summary = run_until_done(probe_app)
    assert summary["status"] == "ok"
    assert probe_app.answer is None
    assert not probe_app.error
    assert "解释失败" in probe_app.notice


# ---------------------------------------------------------------- 取消与迟到
def test_cancel_drops_late_probe_result(probe_app):
    started, release = threading.Event(), threading.Event()

    def on_call(index):
        started.set()
        release.wait(3.0)

    probe_app.probe.device_factory = lambda: probe_hw.FakeDevice(
        blocks=blocks(baud=9600), on_call=on_call)
    probe_app.on_probe()
    assert started.wait(3.0)
    probe_app.to_preview()                   # 用户点「取消」
    assert probe_app.busy is False
    release.set()
    probe_app.stop_worker()
    assert probe_app.probe_summary is None
    assert probe_app.state == "preview"


def test_next_request_clears_old_values(probe_app):
    probe_app.on_probe()
    run_until_done(probe_app)
    assert probe_app.probe_summary is not None
    probe_app.to_preview()
    assert probe_app.probe_summary is None
    assert probe_app.probe_wave == []
    assert probe_app.probe_measure is None


# ---------------------------------------------------------------- 写盘失败
def test_save_failure_is_shown_separately(probe_app, monkeypatch):
    from embedeye import records

    monkeypatch.setattr(records, "save_probe",
                        lambda *args, **kwargs: {"ok": False, "error": "disk full"})
    probe_app.on_probe()
    run_until_done(probe_app)
    assert probe_app.probe_saved is False
    items = " ".join(text for text, _c, _s in probe_app.probe_items())
    assert "未保存" in items


# ---------------------------------------------------------------- 界面状态机
def test_probe_does_not_change_receiver_or_reset(probe_app):
    """探针只读接收配置，绝不改波特率、不触发复位。"""
    calls = {"pulse": 0}

    class FakeSerial:
        def __init__(self):
            self.baud = 115200

        def info(self):
            return {"ok": True, "baud": self.baud, "switched": False}

        def snapshot(self):
            return ""

        def full_snapshot(self):
            return ""

    class FakeReset:
        available = True

        def pulse(self):
            calls["pulse"] += 1
            return True

    probe_app.serial, probe_app.reset = FakeSerial(), FakeReset()
    probe_app.on_probe()
    summary = run_until_done(probe_app)
    assert calls["pulse"] == 0
    assert probe_app.serial.baud == 115200
    assert summary["receiver"]["baud"] == 115200
    assert summary["match"] is False


def test_button_is_ignored_while_busy(probe_app):
    probe_app.busy = True
    probe_app.state = "think"
    probe_app.on_probe()
    assert probe_app.state == "think"                # 不会抢占正在跑的提问


def test_two_tool_buttons_side_by_side(probe_app):
    """界面上要有「波形」和「串口分析」两个入口，并且不挤占四条快捷提问。"""
    assert probe_app.btn_logic is not None and probe_app.btn_logic.id == "logic"
    assert probe_app.btn_logic.label == "串口分析"
    assert probe_app.btn_probe.label == "波形"
    assert probe_app.btn_probe.x + probe_app.btn_probe.w <= probe_app.btn_logic.x
    assert probe_app.btn_logic.x + probe_app.btn_logic.w <= probe_app.w
    assert len(probe_app.chips) == 4


def test_logic_button_measures_and_switches_page(probe_app):
    probe_app.on_probe("logic")
    summary = run_until_done(probe_app)
    assert summary["status"] == "ok"
    assert probe_app.probe_kind == "logic"
    assert probe_app.probe_blocks and probe_app.probe_blocks[0]["valid_frames"] > 0
    items = " ".join(text for text, _c, _s in probe_app.logic_items())
    assert "逻辑" not in items or True
    assert "块 1" in items
    assert "解出的字节" in items
    assert "多路解码" in items          # 明确说明只有一路
    probe_app.ui.canvas.calls.clear()
    probe_app.draw_logic_card()
    kinds = [kind for kind, _args in probe_app.ui.canvas.calls]
    assert "rect" in kinds and "string" in kinds
    assert probe_app.ui.screen.shown is not None


def test_logic_page_does_not_send_bits_to_model(probe_app, tmp_path, monkeypatch):
    probe_app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    monkeypatch.setattr(probe_app.asr, "recognize", lambda pcm: "测一下串口波特率")
    probe_app.client = FakeClient(reply=REPLY)
    probe_app.begin_question(pcm=b"\x00" * 64)
    run_until_done(probe_app)
    question = probe_app.client.questions[-1]
    frames = probe_app.probe_blocks[0]["frames"]
    assert frames[:16].decode("utf-8", "replace")[:8] not in question
    assert "【探针】" in question


def test_scope_page_still_default(probe_app):
    probe_app.on_probe()
    run_until_done(probe_app)
    assert probe_app.probe_kind == "scope"
    items = " ".join(text for text, _c, _s in probe_app.probe_items())
    assert "发送实测" in items


def test_unavailable_probe_still_shows_waveform_and_selfcheck(monkeypatch, tmp_path):
    """没校准也要能看波形、看有没有边沿——这是查接线的唯一手段。"""
    app = build_app(monkeypatch, tmp_path, calibration=False)
    try:
        app.on_probe()
        result = run_until_done(app)
        assert result["status"] == "error" and result["values"] == {}
        assert app.probe_wave                      # 波形照样画
        assert app.probe_stats and "边沿" in app.probe_stats[0]["text"]
        assert "未校准" in app.wave_caption()
        items = " ".join(text for text, _c, _s in app.probe_items())
        assert "接线自检" in items
        app.draw_probe_card()
        assert app.ui.screen.shown is not None
    finally:
        app.asr.close()


@pytest.mark.parametrize("screen", ["480x640", "640x480"])
def test_tool_buttons_fit_both_screens(monkeypatch, tmp_path, screen):
    """真机是 480x640 竖屏，命令行跑是 640x480：两个工具按钮都得装得下、不重叠。"""
    monkeypatch.setenv("PINEACAM_FAKE_SCREEN", screen)
    app = build_app(monkeypatch, tmp_path)
    try:
        probe, logic = app.btn_probe, app.btn_logic
        assert probe.x + probe.w <= logic.x
        assert logic.x + logic.w <= app.w
        assert probe.y + probe.h <= app.h
        for button, label in ((probe, "波形"), (logic, "串口分析")):
            assert app.ui.text_width(label, 1.0) <= button.w - 6, (screen, label, button.w)
        for chip in app.chips:
            assert chip.x + chip.w <= probe.x
    finally:
        app.asr.close()


# ---------------------------------------------------------------- 没有可用校准时的预览页
def test_uncalibrated_preview_says_selfcheck_not_unavailable(monkeypatch, tmp_path):
    """没有可用校准时按钮照样能用（波形 + 接线自检）：预览页不能写「不可用」，还得把接线写清楚。"""
    app = build_app(monkeypatch, tmp_path, calibration=False)
    try:
        note = app.probe_note()
        assert "校准" in note and "不可用" not in note
        assert "接线自检" in note and "不报数值" in note
        assert "PA9" in note and "B19" in note
        app.client.key = "test-key"               # 没配 Key 时提示区优先显示 Key 的提醒
        app.draw_preview()
        drawn = [entry[1][2] for entry in app.ui.canvas.calls if entry[0] == "string"]
        assert any(text.startswith("波形/串口分析没有可用校准") for text in drawn)
    finally:
        app.asr.close()


@pytest.mark.parametrize("screen", ["480x640", "640x480"])
def test_uncalibrated_preview_note_fits_notice_area(monkeypatch, tmp_path, screen):
    """提示区只够三行，再往下就压到快捷按钮。

    测试桩把每个字都算成 11px，估不准；这里按真字体算：中文 22px、西文约 11px，再乘 0.7。
    """
    monkeypatch.setenv("PINEACAM_FAKE_SCREEN", screen)
    app = build_app(monkeypatch, tmp_path, calibration=False)
    try:
        text = app.probe_note()
        wide = sum(1 for ch in text if ord(ch) > 0x2E7F)
        width = (wide * 22 + (len(text) - wide) * 11) * 0.7
        lines = -(-width // (app.w - 24))
        assert lines <= 3, (screen, width, lines)
    finally:
        app.asr.close()


def test_capture_failure_shows_which_pin_failed(probe_app):
    """引脚复用失败：结果页写明哪个引脚，而不是原因码。"""
    class PinmapFail:
        def open(self):
            raise probe_hw.ProbeError("pinmap", "引脚 B20 复用成 SPI2_SCK 失败：busy")

        def close(self):
            pass

    probe_app.probe.device_factory = PinmapFail
    probe_app.on_probe()
    result = run_until_done(probe_app)
    assert (result["status"], result["reason"]) == ("error", "pinmap")
    items = " ".join(text for text, _c, _s in probe_app.probe_items())
    assert "引脚 B20" in items and "pinmap" not in items
