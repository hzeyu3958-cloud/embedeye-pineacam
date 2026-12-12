"""maix.err 桩。"""


def check_raise(ret, message=""):
    if ret:
        raise RuntimeError(message or f"error {ret}")
    return ret
