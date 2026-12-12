"""T0-1/2/3：语音录音要送到识别、拍照失败不能卡在“正在听”、失败要有错误页。

这些用例在电脑上用 maix 桩复现真机问题，修完之前应当失败。
"""
from pcamp.map_api import MapError

from support import FakeClient, wait_until, write_jpeg


class FakeListener:
    def __init__(self, state="done", pcm=b"\x01\x02" * 800):
        self.state = state
        self.pcm = pcm
        self.error = ""


def test_recording_reaches_worker(app, tmp_path, monkeypatch):
    """录音数据要跟着提问走到工作线程（以前固定传 None，识别永远拿不到声音）。"""
    app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    calls = []
    monkeypatch.setattr(app, "start_worker", lambda target, *args: calls.append(args))
    app.state = "listen"
    app.listener = FakeListener(pcm=b"\x10\x20" * 400)

    app.on_listen_finished()

    assert calls, "工作线程没有启动"
    assert calls[0][0] == b"\x10\x20" * 400, "录音数据没有传到工作线程"


def test_camera_failure_returns_to_preview(app, monkeypatch):
    """拍照失败只提示一次，不能把界面停在“正在听”。"""
    monkeypatch.setattr(app, "open_camera", lambda: False)
    app.cam = None
    app.state = "listen"
    app.listener = FakeListener()

    app.on_listen_finished()

    assert app.state == "preview"
    assert app.notice


def test_camera_failure_during_begin_question_not_stuck(app, monkeypatch):
    monkeypatch.setattr(app, "open_camera", lambda: False)
    app.cam = None
    app.state, app.busy = "listen", False

    app.begin_question()

    assert app.state == "preview"
    assert not app.busy


def test_notes_failure_shows_error_page(app):
    """笔记生成失败（断网）要有错误页，主循环不能抛 AttributeError。"""
    app.state = "answer"
    app.answer, app.error, app.busy = None, "", False
    app.client = FakeClient(fail_with=MapError("网络连接失败：板子没有网络"))
    app.session.add("这个报错是什么意思", _fake_answer())

    app.start_worker(app._make_notes)
    assert wait_until(lambda: not app.busy, 3.0)

    assert app.state == "answer"
    assert "网络" in app.error, "失败没有进入错误页"
    items = app.result_items()                      # 以前这里 answer 为 None 会崩
    assert any("网络" in str(text) for text, _, _ in items)


def test_network_error_keeps_app_alive(app, tmp_path):
    """断网先显示错误页，下一次提问仍能正常回答。"""
    app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    app.client = FakeClient(fail_with=MapError("网络连接失败：板子没有网络"))

    app.begin_question("这个报错是什么意思")
    assert wait_until(lambda: not app.busy, 3.0)
    assert app.state == "answer" and app.error
    assert app.result_items()

    app.client = FakeClient()
    app.begin_question("下一步该做什么")
    assert wait_until(lambda: not app.busy and app.answer is not None, 3.0)
    assert app.answer.conclusion.startswith("新")


def _fake_answer():
    from embedeye.answer import Answer
    return Answer(conclusion="缺少 HAL 库", causes=["没加文件"], steps=["加文件"], oral="加文件")
