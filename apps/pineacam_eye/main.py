"""松果之眼 —— 松果CAM (MaixCAM2) 应用入口。

首页启动器会用 python3 在本目录执行这个文件；也可以在板上直接运行调试：
    systemctl stop launcher.service && python3 /maixapp/apps/pineacam_eye/main.py
"""
import logging
import os
import signal
import sys

from maix import app

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from eye import EyeApp  # noqa: E402


def setup_logging():
    handlers = [logging.StreamHandler(sys.stdout)]
    try:
        handlers.append(logging.FileHandler("/tmp/pineacam_eye.log", encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _on_term(*_):
    """被 kill / timeout / 启动器结束时走正常退出流程：关摄像头、清 busy 文件。"""
    app.set_exit_flag(True)


if __name__ == "__main__":
    setup_logging()
    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    EyeApp().run()
