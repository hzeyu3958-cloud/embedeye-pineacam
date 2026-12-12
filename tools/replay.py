"""回放一条提问记录：没板子的人也能看到同一次诊断的输入和输出。

用法：
    python tools/replay.py <记录目录>                 # 默认 --offline
    python tools/replay.py <记录目录> --live          # 用原照片和串口重新请求模型

--offline 只读 response.txt，重新解析，不与 answer.json 一致就报错（退出码 1）。
--live 结果另存到 <记录目录>/replay-<时间戳>/，绝不覆盖原记录。
"""
import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(ROOT, "apps", "embedeye"), os.path.join(ROOT, "shared")):
    if path not in sys.path:
        sys.path.insert(0, path)

from embedeye import answer, pipeline, records          # noqa: E402
from embedeye.kb import KnowledgeBase                   # noqa: E402

KB_DIR = os.path.join(ROOT, "apps", "embedeye", "kb")


def compare(parsed, saved):
    """逐字段比较解析结果，返回不一致的字段名。"""
    diffs = []
    if parsed.conclusion != saved.get("conclusion", ""):
        diffs.append("conclusion")
    if list(parsed.causes) != list(saved.get("causes", [])):
        diffs.append("causes")
    if list(parsed.steps) != list(saved.get("steps", [])):
        diffs.append("steps")
    if parsed.oral != saved.get("oral", ""):
        diffs.append("oral")
    return diffs


def replay_offline(directory, out=print):
    """用已存 response.txt 重新解析并打印；返回是否与原记录一致。"""
    rec = records.load(directory)
    if not rec["response"]:
        out(f"记录里没有 response.txt：{directory}")
        return False
    parsed = answer.parse(rec["response"])
    out(f"问题：{rec['question']}")
    out(f"结论：{parsed.conclusion}")
    for item in parsed.causes:
        out(f"原因：{item}")
    for number, step in enumerate(parsed.steps, 1):
        out(f"{number}. {step}")
    out(f"口播：{parsed.oral}")
    if not rec["answer"]:
        out("（记录里没有 answer.json，只打印解析结果）")
        return True
    diffs = compare(parsed, rec["answer"])
    if diffs:
        out(f"与 answer.json 不一致：{'、'.join(diffs)}")
        return False
    out("与 answer.json 完全一致")
    return True


def replay_live(directory, out=print):
    """用原始照片和串口重新请求模型，结果另存，不动原记录。"""
    from pcamp.config import load
    from pcamp.map_api import MapClient, MapError

    rec = records.load(directory)
    if not rec["photo"]:
        out(f"记录里没有 photo.jpg：{directory}")
        return False
    cfg = load()                                  # 密钥只从配置或环境变量读
    client = MapClient(cfg)
    if not client.key:
        out("没有 API Key：先设置环境变量 MODELBEST_API_KEY（或写入 config.json）")
        return False
    use_kb = bool(rec["meta"].get("use_kb", True))
    kb = KnowledgeBase(KB_DIR) if use_kb else None
    try:
        result = pipeline.diagnose(client, kb, rec["question"], rec["photo"],
                                   serial_text=rec["serial"], use_kb=use_kb,
                                   model=rec["meta"].get("model") or cfg.get("ee_model"))
    except MapError as exc:
        out(f"请求失败：{exc}")
        return False
    target = os.path.join(directory, "replay-" + time.strftime("%Y%m%d_%H%M%S"))
    ok = records.save(target, rec["question"], result, jpeg=rec["photo"], serial_text=rec["serial"],
                      use_kb=use_kb, baud=rec["meta"].get("serial_baud"),
                      baud_switched=rec["meta"].get("serial_baud_switched", False),
                      extra={"replay_of": os.path.basename(os.path.normpath(directory))})
    out(f"结论：{result.answer.conclusion}")
    out(f"耗时：{result.elapsed_s:.2f}s；结果已存到 {target}" if ok else "结果写入失败，请看日志")
    return ok


def main(argv=None):
    parser = argparse.ArgumentParser(description="回放一条 EmbedEye 提问记录")
    parser.add_argument("record", help="记录目录，如 data/records/20261212_101500")
    parser.add_argument("--offline", action="store_true", help="用 response.txt 重新解析（默认）")
    parser.add_argument("--live", action="store_true", help="用原照片和串口重新请求模型")
    args = parser.parse_args(argv)

    directory = args.record
    if not os.path.isdir(directory) and not os.path.isabs(directory):
        candidate = os.path.join(ROOT, directory)
        if os.path.isdir(candidate):
            directory = candidate
    if not os.path.isdir(directory):
        parser.error(f"找不到记录目录：{args.record}")
    ok = replay_live(directory) if args.live else replay_offline(directory)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
