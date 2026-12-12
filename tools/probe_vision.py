"""视觉能力探测（在板子上跑）：OCR 与强版视觉模型在屏幕截图上的表现，固定格式输出是否稳定，相机高分辨率是否可用。

用法：python3 /root/pineacam_dev/probe_vision.py
测试图：/root/pineacam_dev/error_screen_{1280,640}.jpg（带编译报错的代码截图）
"""
import base64
import json
import re
import sys
import time

import requests

sys.path.insert(0, "/maixapp/apps/pineacam_eye")
from pcamp.config import load  # noqa: E402

cfg = load()
H = {"Authorization": "Bearer " + cfg["api_key"], "Content-Type": "application/json"}
PX = {"https": cfg["proxy"]}

ANSWER_FMT = (
    "你是嵌入式实验现场的 AI 助教。根据【画面】和用户的【问题】回答。\n"
    "要求：先结论，再可能原因，后检查步骤（3到5条，每条一句话，可直接照做）。"
    "看不清或画面里没有相关内容时直说，不要编造；硬件判断用“可能原因 + 检查建议”的说法。只用中文。\n"
    "严格按下面的格式输出，不要有其他内容：\n"
    "【结论】一句话\n"
    "【可能原因】用分号分隔，2到4条\n"
    "【检查步骤】\n1. \n2. \n3. \n"
    "【口播】用一两句口语说出结论和最重要的一步，不超过60字"
)


def post(model, content, max_tokens=600, system=None):
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content}]
    t = time.monotonic()
    r = requests.post(cfg["base_url"] + "/v1/chat/completions", headers=H, proxies=PX, timeout=(10, 180),
                      data=json.dumps({"model": model, "messages": messages, "stream": False,
                                       "max_tokens": max_tokens}, ensure_ascii=False).encode())
    if r.status_code != 200:
        return f"HTTP {r.status_code} {r.text[:160]}", time.monotonic() - t
    return r.json()["choices"][0]["message"]["content"], time.monotonic() - t


def image_part(path):
    with open(path, "rb") as f:
        return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()}}


MARKS = ["【结论】", "【可能原因】", "【检查步骤】", "【口播】"]
for res in ("1280", "640"):
    path = f"/root/pineacam_dev/error_screen_{res}.jpg"
    text, dt = post("MiniCPM-OCR-1.0", [image_part(path), {"type": "text", "text": "识别图中所有文字，保持原有排版。"}])
    print(f"\n===== OCR @{res}: {dt:.1f}s =====\n{text[:420]}")
    for q in ("这个报错是什么意思，怎么解决？", "帮我看看这段代码是什么意思"):
        text, dt = post("MiniCPM-V-4.7-35B-A3B",
                        [image_part(path), {"type": "text", "text": f"【问题】{q}"}], system=ANSWER_FMT)
        marks = sum(1 for m in MARKS if m in text)
        print(f"\n===== V 35B @{res} q={q[:10]}: {dt:.1f}s 标记齐全 {marks}/4 =====\n{text[:600]}")

print("\n===== 相机高分辨率 =====")
from maix import camera  # noqa: E402
for w, h in ((1280, 720), (1920, 1080), (2560, 1440)):
    try:
        cam = camera.Camera(w, h)
        time.sleep(1.0)
        img = cam.read()
        j = img.to_jpeg(90).to_bytes()
        cam.close()
        print(f"{w}x{h}: OK frame {img.width()}x{img.height()} jpeg {len(j)} bytes")
    except Exception as exc:
        print(f"{w}x{h}: FAIL {type(exc).__name__}: {str(exc)[:100]}")
    time.sleep(0.5)
