"""与 pineapi2-ota 更新器的协作约定（与官方预装应用 device/ota_integration.py 一致）：

- 使用摄像头 / 麦克风 / 模型会话期间，把自己的 PID 写进 busy 文件，用完删除，
  然后执行一次 `boot.py resume`，让等待空闲的更新可以安装；
- PID 已不存在即视为空闲，所以崩溃不会卡住更新；
- 全部尽力而为、绝不抛异常：没有 /maixapp/modelbest 时全部是空操作。
"""
import os
import subprocess
import sys
from pathlib import Path


def _root():
    return Path(os.environ.get("MODELBEST_ROOT", "/maixapp/modelbest"))


def _busy_file():
    return Path(os.environ.get("MODELBEST_BUSY_FILE", str(_root() / "run" / "busy")))


def _enabled():
    return _root().is_dir() or _busy_file().parent.is_dir()


def write_busy():
    if not _enabled():
        return False
    path = _busy_file()
    tmp = path.with_name(path.name + "." + str(os.getpid()))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(str(os.getpid()))
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def clear_busy():
    """只在 busy 文件里仍是本进程 PID 时才删除。"""
    path = _busy_file()
    try:
        if path.read_text().strip() != str(os.getpid()):
            return False
        path.unlink()
        return True
    except OSError:
        return False


def resume_updater():
    boot = _root() / "boot.py"
    if not boot.is_file():
        return False
    try:
        subprocess.Popen([sys.executable, str(boot), "resume"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


class busy_guard:
    """with busy_guard(): ...  在一段占用媒体/模型的任务期间持有 busy 文件。"""

    def __enter__(self):
        write_busy()
        return self

    def __exit__(self, *exc):
        if clear_busy():
            resume_updater()
        return False
