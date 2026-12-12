"""pytest 公共设置：把 maix 桩和仓库模块接进 sys.path，提供可用的 EmbedEyeApp。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FAKE_MAIX = Path(__file__).resolve().parent / "fake_maix"
# 顺序敏感：maix 桩必须排在最前面
for path in (FAKE_MAIX, ROOT / "apps" / "embedeye", ROOT / "shared"):
    p = str(path)
    if p in sys.path:
        sys.path.remove(p)
    sys.path.insert(0, p)


@pytest.fixture
def app(tmp_path, monkeypatch):
    """一个跑在电脑上的 EmbedEyeApp：界面/摄像头都是桩，不联网、不出声。"""
    monkeypatch.setenv("PINEACAM_EE_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("PINEACAM_EE_SERIAL", "0")      # 默认不碰串口，需要的用例自己塞 probe
    monkeypatch.delenv("PINEACAM_EE_AUTO", raising=False)
    import embedeye.ee as ee

    monkeypatch.setattr(ee, "beep", lambda *a, **k: None)
    a = ee.EmbedEyeApp()
    a.cfg["speak"] = False
    a.JOIN_TIMEOUT = 0.2
    yield a
    a.stop_worker()
    a.asr.close()
