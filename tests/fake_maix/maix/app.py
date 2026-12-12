"""maix.app 桩：退出标志与系统配置 KV。"""

_state = {"exit": False, "kv": {}}


def need_exit():
    return _state["exit"]


def set_exit_flag(flag=True):
    _state["exit"] = bool(flag)


def get_sys_config_kv(group, key, default=None):
    return _state["kv"].get((group, key), default)


def set_sys_config_kv(group, key, value):
    _state["kv"][(group, key)] = value
    return True
