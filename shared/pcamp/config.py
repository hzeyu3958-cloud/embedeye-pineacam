"""应用配置：默认值 <- /root/pineacam/config.json <- 环境变量。

Key 永远不写进代码或日志。api_key 留空时读环境变量 MODELBEST_API_KEY（与官方预装应用同名）。
"""
import json
import os

DEFAULTS = {
    "api_key": "",
    "base_url": "https://api.modelbest.cn",
    # 板子没连 Wi-Fi 时可走电脑的 USB 隧道：tools/usbbridge.py 启动后填 http://127.0.0.1:18080
    "proxy": "",
    "vision_model": "MiniCPM-V-4.7-35B-A3B",   # 同图对比：强版能读包装上的字，只慢 0.3s
    "tts_model": "VoxCPM2",
    "tts_voice": "default",
    "volume": 80,              # 软件音量 0-100
    "speak": True,             # 识别结果是否语音播报
    # ---- EmbedEye ----
    "ee_model": "MiniCPM-V-4.7-35B-A3B",   # 助教用：同图对比明显强于 1B，只慢 0.3s
    "ee_capture": [1280, 720],             # 拍照分辨率；相机实测最高支持 1280x720，屏幕文字更清晰
    "ee_mic_volume": 55,                   # 麦克风增益；100 时外放会削波
    "ee_auto_ai_isp": True,                # 语音识别占用 NPU，需要关闭 AI-ISP（会略降弱光画质）
    # 目标板调试串口：只接 目标板 TX -> 相机 RX + 共地，3.3V 电平
    "ee_serial": True,
    "ee_serial_device": "/dev/ttyS4",
    "ee_serial_baud": 115200,
    "ee_serial_auto_baud": True,           # 收到乱码自动试其它速率；采集用例时必须关掉
    "ee_serial_pins": [["A21", "UART4_TX"], ["A22", "UART4_RX"]],
    # 自动复位：相机 GPIO（平时低、复位时给高）→ 三极管 → 目标板 NRST。空 = 不接，体检发现问题也不去复位
    "ee_reset_pin": "",
    "ee_reset_hold_ms": 150,
    "ee_reset_recheck_s": 5.0,             # 见到 [boot] 后再等这么久才复查；F06 要 3 秒才进 HardFault
    # 单路信号探针（测目标板 PA9 的实际波特率）：默认关闭，关闭时不初始化 SPI、不读校准文件
    "ee_probe_enabled": False,
    "ee_probe_calibration": "",            # 校准文件路径；空 = 没有可用校准：只画波形、做接线自检，不报数值
    "ee_probe_board": "",                  # 可选：核对校准是不是这块板做的
    "ee_probe_software": "",               # 可选：镜像/软件版本，变了就要重新校准
    "camera": [640, 480],
    "jpeg_quality": 90,
    "ae_settle_s": 1.2,        # 官方实测：前 ~1s 的帧曝光未收敛，发白
    "prompt": (
        "你是用户的随身视觉助手。用不超过两句的中文口语，直接说出你看到了什么："
        "物体、文字、人在做什么。只用中文，不要夹杂英文。不要说“这张图片”“图中”之类的话，像亲眼看到一样说。"
    ),
}

CONFIG_PATH = os.environ.get("PINEACAM_CONFIG", "/root/pineacam/config.json")

TRUTHY = ("1", "true", "yes", "on")


def as_bool(value, default=False):
    """把 true/1/"true"/"false"/"0" 都解析成布尔。配置里写成字符串是常事。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if not text:
        return default
    return text in TRUTHY


def load(path=None):
    cfg = dict(DEFAULTS)
    path = path or CONFIG_PATH
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    cfg["ee_probe_enabled"] = as_bool(cfg.get("ee_probe_enabled"), False)
    cfg["api_key"] = (cfg.get("api_key") or "").strip() or os.environ.get("MODELBEST_API_KEY", "").strip()
    cfg["proxy"] = (cfg.get("proxy") or "").strip() or os.environ.get("PINEACAM_PROXY", "").strip()
    if os.environ.get("PINEACAM_SPEAK") is not None:          # 调试：PINEACAM_SPEAK=0 只出字不出声
        cfg["speak"] = as_bool(os.environ["PINEACAM_SPEAK"])
    if os.environ.get("PINEACAM_EE_SERIAL") is not None:      # 调试：PINEACAM_EE_SERIAL=0 不碰串口
        cfg["ee_serial"] = as_bool(os.environ["PINEACAM_EE_SERIAL"])
    if os.environ.get("PINEACAM_EE_SERIAL_AUTO_BAUD") is not None:   # 采 F01 时置 0，别把乱码洗掉
        cfg["ee_serial_auto_baud"] = as_bool(os.environ["PINEACAM_EE_SERIAL_AUTO_BAUD"])
    env_probe = os.environ.get("PINEACAM_EE_PROBE_ENABLED")  # 探针开关：默认关；开了但没有校准只做接线自检
    if env_probe is not None:
        cfg["ee_probe_enabled"] = as_bool(env_probe)
    env_calibration = os.environ.get("PINEACAM_EE_PROBE_CALIBRATION")
    if env_calibration is not None:
        cfg["ee_probe_calibration"] = env_calibration.strip()
    env_reset = os.environ.get("PINEACAM_EE_RESET_PIN")
    if env_reset is not None:                                 # 形如 A23 或 A23=GPIOA23；空串=关闭
        cfg["ee_reset_pin"] = env_reset.strip()
    if os.environ.get("PINEACAM_EE_RESET_RECHECK_S") is not None:   # 调小它只为自测，别在演示里改
        try:
            cfg["ee_reset_recheck_s"] = float(os.environ["PINEACAM_EE_RESET_RECHECK_S"])
        except ValueError:
            pass
    return cfg


def has_key(cfg):
    return bool(cfg.get("api_key"))
