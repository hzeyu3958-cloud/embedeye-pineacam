"""MAP 文本模型能力探测（在板子上跑）：意图分类的可靠性、function call 支持、耗时。

用法：python3 /root/pineacam_dev/probe_agent.py
"""
import json
import sys
import time

import requests

sys.path.insert(0, "/maixapp/apps/pineacam_eye")
from pcamp.config import load  # noqa: E402

cfg = load()
H = {"Authorization": "Bearer " + cfg["api_key"], "Content-Type": "application/json"}
PX = {"https": cfg["proxy"]}
INTENTS = ["wiring", "code", "error", "guide", "freertos", "notes", "other"]

ROUTER_SYS = (
    "你是嵌入式实验助手的意图分类器。把用户问题归入且仅归入以下类别之一：\n"
    "wiring(电路接线检查) / code(代码解释) / error(编译或运行报错分析) / guide(实验步骤引导) / "
    "freertos(FreeRTOS调试) / notes(整理学习笔记) / other\n"
    '只输出一行 JSON，不要任何其他文字：{"intent": "类别", "keywords": ["用于检索知识库的关键词", "最多4个"]}'
)
TOOLS = [{
    "type": "function",
    "function": {
        "name": "classify_intent",
        "description": "把用户的嵌入式实验问题归类，并给出知识库检索关键词",
        "parameters": {
            "type": "object",
            "properties": {
                "intent": {"type": "string", "enum": INTENTS},
                "keywords": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["intent", "keywords"],
        },
    },
}]


def chat(model, messages, **kw):
    t = time.monotonic()
    r = requests.post(cfg["base_url"] + "/v1/chat/completions", headers=H, proxies=PX, timeout=(10, 120),
                      data=json.dumps({"model": model, "messages": messages, "stream": False, **kw},
                                      ensure_ascii=False).encode())
    if r.status_code != 200:
        return {"content": f"HTTP {r.status_code} {r.text[:120]}"}, time.monotonic() - t
    return r.json()["choices"][0]["message"], time.monotonic() - t


def parse_json(text):
    """从模型输出里尽力抠出一行 JSON。"""
    try:
        return json.loads(text)
    except Exception:
        pass
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        return json.loads(text[a:b + 1])
    except Exception:
        return None


QUESTIONS = [
    "帮我看看这个LED接线有没有问题",
    "这个 undefined reference 是什么意思",
    "为什么我的任务一直不运行",
    "我要做按键控制LED，下一步干什么",
    "这段C代码是什么意思",
    "把刚才的问题整理成笔记",
    "今天天气怎么样",
]

for model in ("MiniCPM5-2B", "MiniCPM5-15B-A2.5B"):
    ok_text = ok_tools = 0
    for q in QUESTIONS:
        m, dt = chat(model, [{"role": "system", "content": ROUTER_SYS}, {"role": "user", "content": q}], max_tokens=150)
        j = parse_json(m.get("content") or "")
        ok_text += bool(j and j.get("intent") in INTENTS and isinstance(j.get("keywords"), list))
        line = f"[{model}] text {dt:4.1f}s  {q[:14]:<16} -> {json.dumps(j, ensure_ascii=False)[:90] if j else m.get('content')!r}"
        m2, dt2 = chat(model, [{"role": "user", "content": q}], tools=TOOLS, max_tokens=150)
        tc = m2.get("tool_calls")
        if tc:
            args = parse_json(tc[0]["function"]["arguments"])
            ok_tools += bool(args and args.get("intent") in INTENTS)
            line += f"\n{'':29} tools {dt2:4.1f}s -> {json.dumps(args, ensure_ascii=False)[:90] if args else tc[0]['function']['arguments'][:90]}"
        else:
            line += f"\n{'':29} tools {dt2:4.1f}s -> NO tool_calls, content={str(m2.get('content'))[:60]!r}"
        print(line, flush=True)
    print(f"== {model}: 纯文本 JSON 合格 {ok_text}/{len(QUESTIONS)}，function call 合格 {ok_tools}/{len(QUESTIONS)}\n", flush=True)
