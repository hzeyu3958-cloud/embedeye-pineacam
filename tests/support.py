"""测试用的小工具：假模型客户端、假进程、等待条件。"""
import subprocess
import threading
import time


def wait_until(pred, timeout=3.0, interval=0.02):
    """轮询等待 pred() 为真；超时返回 False（测试里直接 assert）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return pred()


def write_jpeg(path, data=b"\xff\xd8fake-jpeg\xff\xd9"):
    path.write_bytes(data)
    return path


ANSWER_OK = "【结论】\n{word}回答\n【可能原因】\n{word}原因\n【检查步骤】\n1. {word}步骤\n【口播】\n{word}"


class FakeClient:
    """假 MAP 客户端：按问题内容返回固定答案或抛异常。"""

    key = "test-key"

    def __init__(self, block_on=None, fail_with=None, reply=None):
        self.questions = []
        self.images = []
        self.gate = threading.Event()
        self.block_on = block_on
        self.fail_with = fail_with
        self.reply = reply
        self.lock = threading.Lock()

    def complete(self, model, messages, max_tokens=600, images=None):
        content = messages[-1]["content"]
        with self.lock:
            self.questions.append(content)
            self.images.append(bool(images))
        if self.block_on and self.block_on in content:
            self.gate.wait(10.0)
            return ANSWER_OK.format(word="旧")
        if self.fail_with is not None:
            raise self.fail_with
        if self.reply is not None:
            return self.reply
        return ANSWER_OK.format(word="新")

    def release(self):
        self.gate.set()

    def tts_wav_stream(self, *args, **kwargs):
        return iter(())


class FakeStdin:
    def __init__(self):
        self.closed = False
        self.data = bytearray()

    def write(self, data):
        self.data += data
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class FakeProc:
    """假 aplay 进程：只有在 terminate()/kill() 之后才算退出。"""

    def __init__(self):
        self.stdin = FakeStdin()
        self.exited = threading.Event()
        self.terminated = False
        self.killed = False

    def wait(self, timeout=None):
        if self.exited.wait(timeout):
            return 0
        raise subprocess.TimeoutExpired("aplay", timeout)

    def poll(self):
        return 0 if self.exited.is_set() else None

    def terminate(self):
        self.terminated = True
        self.exited.set()

    def kill(self):
        self.killed = True
        self.exited.set()
