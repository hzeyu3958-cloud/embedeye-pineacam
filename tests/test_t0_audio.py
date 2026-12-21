"""T0-5：“停止”要能打断正在排空的尾音；以及流式剥 WAV 头时不能把头当音频放出来。"""
import threading
import time

from pcamp.audio_out import AplaySink, WavStreamParser

from support import FakeProc


def _header(fmt_size, data_size=b"\xff\xff\xff\xff"):
    return (b"RIFF" + b"\xff\xff\xff\xff" + b"WAVE" + b"fmt " + fmt_size
            + b"\x01\x00\x01\x00" + (24000).to_bytes(4, "little")
            + (48000).to_bytes(4, "little") + b"\x02\x00\x10\x00"
            + b"data" + data_size)


def test_parser_strips_the_header_when_a_chunk_length_is_bogus():
    """MAP 的长度字段可能是 0xffffffff：按它跳会把 data 整个跳过去，整段 RIFF 头就当 PCM 放出来了。"""
    parser = WavStreamParser()
    assert parser.feed(_header(b"\xff\xff\xff\xff") + b"PCM!") == b"PCM!"
    assert parser.rate == 24000


def test_parser_waits_for_the_data_chunk_when_a_chunk_length_is_bogus():
    parser = WavStreamParser()
    assert parser.feed(_header(b"\xff\xff\xff\xff")[:-12]) == b""
    assert parser.feed(b"data\xff\xff\xff\xff") == b""
    assert parser.feed(b"PCM!") == b"PCM!"


def test_parser_still_reads_a_normal_header():
    parser = WavStreamParser()
    assert parser.feed(_header((16).to_bytes(4, "little"), (4).to_bytes(4, "little")) + b"PCM!") == b"PCM!"
    assert parser.rate == 24000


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
