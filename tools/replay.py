"""回放一条提问记录：没板子的人也能看到同一次诊断的输入和输出。

用法：
    python tools/replay.py <记录目录>                 # 默认 --offline
    python tools/replay.py <记录目录> --live          # 用原照片和串口重新请求模型
    python tools/replay.py <记录目录> --offline --probe   # 探针记录：用原始块重算

--offline 只读 response.txt，重新解析，不与 answer.json 一致就报错（退出码 1）。
--live 结果另存到 <记录目录>/replay-<时间戳>/，绝不覆盖原记录。
--probe 只读 probe/ 下的原始块和校准快照重算，不碰硬件、不请求模型；
        块被改过（SHA-256 不符）、缺文件、算法版本对不上都返回非零退出码。
"""
import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(ROOT, "apps", "embedeye"), os.path.join(ROOT, "shared")):
    if path not in sys.path:
        sys.path.insert(0, path)

from embedeye import answer, pipeline, probe, records   # noqa: E402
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


def replay_probe(directory, out=print):
    """用记录里的原始块 + 校准快照重算，比较状态/原因/数值；返回是否一致。

    这是探针记录唯一的复核方式：记录里可能没有照片、没有 response.txt，
    所以不能走 replay_offline。原记录只读，绝不写回。
    """
    record = records.load_probe(directory)
    if record is None:
        out(f"记录里没有 probe/meta.json：{directory}")
        return False
    saved = record.get("measurement") or {}
    if not saved:
        out("probe/measurement.json 缺失或损坏")
        return False
    if saved.get("algorithm", probe.ALGORITHM) != probe.ALGORITHM:
        out(f"算法版本不同（记录 {saved.get('algorithm')}，本地 {probe.ALGORITHM}）：不复现")
        return False
    broken = []
    for block in record["blocks"]:
        raw = block["raw"]
        if block.get("sha256") and records.sha256(raw) != block["sha256"]:
            broken.append("块 %s 的 SHA-256 与记录不符（文件被改过）" % block["index"])
        if not block.get("error") and block.get("expected_len") is not None \
                and len(raw) != int(block["expected_len"]):
            broken.append("块 %s 长度 %d，记录里是 %s" % (block["index"], len(raw),
                                                    block["expected_len"]))
        if block.get("error"):
            out("注意：块 %s 采集时就有错误（%s），按采集错误处理" % (block["index"], block["error"]))
    if broken:
        for line in broken:
            out(line)
        return False
    measurement = probe.measure_uart(record["blocks"], record["calibration"])
    source = record.get("source") or measurement.get("source") or ""
    out(f"记录：{record['dir']}（来源 {source}，请求 {record.get('request', '')}）")
    if source == "synthetic":
        out("模拟：这是合成样本，不是硬件实测")
    if measurement["status"] == "ok":
        values = measurement["values"]
        out("重算：%s %.1f Bd（位宽 %.3f µs），有效帧 %d，用了 %s 块"
            % (measurement["status"], values["baud_bd"], values["bit_us"],
               measurement["quality"].get("valid_frames", 0),
               "/".join(str(i) for i in measurement.get("used_blocks") or [])))
    else:
        out("重算：%s（%s）%s" % (measurement["status"], measurement.get("reason", ""),
                             measurement.get("message", "")))
    summary = record.get("summary")
    if isinstance(summary, dict):
        receiver = summary.get("receiver") or {}
        if receiver.get("known"):
            out("接收配置：%d Bd%s" % (receiver["baud"], "（自动切换过）"
                                   if receiver.get("switched") else ""))
        else:
            out("接收配置：记录里没有（当时状态未知）")

    diffs = compare_measurement(measurement, saved)
    if diffs:
        out(f"与 measurement.json 不一致：{'、'.join(diffs)}")
        return False
    out("与 measurement.json 一致（状态、原因、使用块、数值都在显示精度内相同）")
    if os.path.isfile(os.path.join(directory, "response.txt")):
        out("（这条记录还有模型回复，不加 --probe 可以复核回答解析）")
    return True


def compare_measurement(recomputed, saved):
    """逐项比较两次测量，返回不一致的字段名。数值按显示精度比。"""
    diffs = []
    for key in ("status", "reason", "algorithm"):
        if (recomputed.get(key) or "") != (saved.get(key) or ""):
            diffs.append(key)
    if list(recomputed.get("used_blocks") or []) != list(saved.get("used_blocks") or []):
        diffs.append("used_blocks")
    left = recomputed.get("values") or {}
    right = saved.get("values") or {}
    if set(left) != set(right):
        diffs.append("values")
    else:
        for key, value in right.items():
            if key == "baud_bd":
                if abs(float(left[key]) - float(value)) > 0.51:
                    diffs.append("values.baud_bd")
            elif key == "bit_us":
                if abs(float(left[key]) - float(value)) > 0.0051:
                    diffs.append("values.bit_us")
            elif left[key] != value:
                diffs.append("values." + key)
    quality_left = recomputed.get("quality") or {}
    quality_right = saved.get("quality") or {}
    for key in ("valid_frames", "bad_frames", "blocks_used"):
        if key in quality_right and quality_left.get(key) != quality_right.get(key):
            diffs.append("quality." + key)
    return diffs


def main(argv=None):
    parser = argparse.ArgumentParser(description="回放一条 EmbedEye 提问记录")
    parser.add_argument("record", help="记录目录，如 data/records/20261212_101500")
    parser.add_argument("--offline", action="store_true", help="用 response.txt 重新解析（默认）")
    parser.add_argument("--live", action="store_true", help="用原照片和串口重新请求模型")
    parser.add_argument("--probe", action="store_true",
                        help="探针记录：用 probe/ 里的原始块和校准快照重算（无板、无密钥）")
    args = parser.parse_args(argv)
    if args.probe and args.live:
        parser.error("--probe 只做离线重算，不能和 --live 一起用")

    directory = args.record
    if not os.path.isdir(directory) and not os.path.isabs(directory):
        candidate = os.path.join(ROOT, directory)
        if os.path.isdir(candidate):
            directory = candidate
    if not os.path.isdir(directory):
        parser.error(f"找不到记录目录：{args.record}")
    if args.probe:
        ok = replay_probe(directory)
    else:
        ok = replay_live(directory) if args.live else replay_offline(directory)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
