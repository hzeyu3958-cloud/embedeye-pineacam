"""T0-4：取消后旧线程不许覆盖新回答。"""
import time

import pytest

from support import FakeClient, wait_until, write_jpeg


def test_stale_worker_cannot_overwrite(app, tmp_path):
    app.JOIN_TIMEOUT = 0.2
    app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    client = FakeClient(block_on="第一个问题")
    app.client = client

    app.begin_question("第一个问题")
    assert wait_until(lambda: len(client.questions) == 1)
    app.stop_worker()                                  # 取消第一个问答

    app.begin_question("第二个问题")                    # 新问答
    assert wait_until(lambda: app.answer is not None, 3.0)
    assert app.answer.conclusion.startswith("新")

    client.release()                                   # 旧线程现在才返回
    time.sleep(0.4)

    assert app.answer.conclusion.startswith("新"), "旧线程覆盖了新回答"
    assert app.state == "answer"
    assert app.busy is False
    assert app.status == "完成"


def test_stop_worker_joins(app, tmp_path):
    app.JOIN_TIMEOUT = 2.0
    app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    client = FakeClient()
    app.client = client

    app.begin_question("这个报错是什么意思")
    assert wait_until(lambda: not app.busy, 3.0)
    app.stop_worker()
    assert app.worker is None or not app.worker.is_alive()


@pytest.mark.parametrize("question", ["第一个问题", "第二个问题"])
def test_worker_starts_with_job_token(app, tmp_path, question):
    """每个工作线程拿到独立的 job，用来判断自己是否过期。"""
    app.auto_image = str(write_jpeg(tmp_path / "q.jpg"))
    app.client = FakeClient()
    seen = {}

    def target(job, key):
        seen["job"], seen["key"] = job, key

    app.start_worker(target, "k")
    assert wait_until(lambda: "job" in seen)
    assert seen["key"] == "k"
    assert hasattr(seen["job"], "cancel")
    app.stop_worker()
