"""T0-5：“停止”要能打断正在排空的尾音。"""
import threading
import time

from pcamp.audio_out import AplaySink

from support import FakeProc


def test_stop_interrupts_drain():
    sink = AplaySink(volume=80)
    proc = FakeProc()
    sink.proc, sink.rate = proc, 24000
    result = {}

    def closer():
        started = time.monotonic()
        result["drained"] = sink.close(drain_timeout=5.0)
        result["elapsed"] = time.monotonic() - started

    thread = threading.Thread(target=closer)
    thread.start()
    time.sleep(0.2)
    sink.stop()                      # 用户点“停止”
    thread.join(3.0)

    assert not thread.is_alive(), "close() 还在等 aplay 放完尾音"
    assert result["elapsed"] < 1.5
    assert proc.terminated or proc.killed
    assert result["drained"] is False


def test_close_drains_normally():
    sink = AplaySink(volume=80)
    proc = FakeProc()
    sink.proc, sink.rate = proc, 24000
    proc.exited.set()

    assert sink.close(drain_timeout=2.0) is True
    assert proc.stdin.closed


def test_stop_without_process_is_noop():
    AplaySink(volume=80).stop()
