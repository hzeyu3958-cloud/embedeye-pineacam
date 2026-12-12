"""三组对比评测：A 只拍照、B 拍照+知识库、C 拍照+知识库+串口。

用法：

    python tools/eval.py run                      # 跑全部用例，自动出报告
    python tools/eval.py run --only F01,N01       # 先跑几个试
    python tools/eval.py run --dry-run            # 只列计划，不请求模型
    python tools/eval.py sheet  eval/run-xxx      # 生成打乱顺序的盲评表
    python tools/eval.py score  blind.csv blind.key.csv
    python tools/eval.py report eval/run-xxx      # 重新生成报告

每次调用写成 <run>/<用例>/<组><次数>.json，已存在的跳过，所以中断后重跑同一条命令就是断点续跑。
质量分只能人打：sheet 把同一用例同一轮的三份答案打乱编号，组名单独存在 key 文件里；
score 只做平均，不替人判断好坏。
"""
import argparse
import csv
import json
import os
import random
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(ROOT, "apps", "embedeye"), os.path.join(ROOT, "shared")):
    if path not in sys.path:
        sys.path.insert(0, path)

import yaml                                             # noqa: E402

from embedeye import pipeline                           # noqa: E402
from embedeye.kb import KnowledgeBase                   # noqa: E402

CASES_DIR = os.path.join(ROOT, "testcases")
KB_DIR = os.path.join(ROOT, "apps", "embedeye", "kb")
EVAL_DIR = os.path.join(ROOT, "eval")

GROUPS = ("A", "B", "C")
GROUP_DESC = {"A": "只给照片", "B": "照片+知识库", "C": "照片+知识库+串口"}

BLIND_COLUMNS = ["用例", "轮次", "答案编号", "回答",
                 "定位准确1-5", "可执行1-5", "无编造1-5", "备注"]
KEY_COLUMNS = ["用例", "轮次", "答案编号", "组"]
METRICS = ["定位准确", "可执行", "无编造"]


# ---------------------------------------------------------------- 用例
def _read_photo(case):
    path = os.path.join(case["_dir"], case.get("photo") or "photo.jpg")
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as f:
        data = f.read()
    if not (data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9"):
        raise ValueError("%s 不是合法 JPEG" % path)
    return data


def _read_serial(case):
    path = os.path.join(case["_dir"], case.get("serial") or "serial.txt")
    if not os.path.isfile(path):
        return ""
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "replace")


def load_cases(cases_dir=CASES_DIR):
    """读全部用例，附带照片字节、串口文本和缺失清单。"""
    cases = []
    for name in sorted(os.listdir(cases_dir)):
        path = os.path.join(cases_dir, name, "case.yaml")
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            case = yaml.safe_load(f) or {}
        case["_dir"] = os.path.join(cases_dir, name)
        case.setdefault("id", name)
        case["synthetic"] = bool(case.get("synthetic", False))
        case["photo_bytes"] = _read_photo(case)
        case["serial_text"] = _read_serial(case)
        case["missing"] = []
        if case["photo_bytes"] is None:
            case["missing"].append("photo")
        if not case["serial_text"]:
            case["missing"].append("serial")
        cases.append(case)
    return cases


def group_inputs(case, group):
    """每组给什么：返回 (use_kb, serial_text)。"""
    if group == "A":
        return False, ""
    if group == "B":
        return True, ""
    return True, case.get("serial_text", "")


def plan(cases, groups=GROUPS, repeats=3):
    """返回 [(case, group, repeat)]，顺序固定，方便断点续跑。"""
    return [(case, group, repeat)
            for case in cases
            for group in groups
            for repeat in range(1, repeats + 1)]


# ---------------------------------------------------------------- 结果文件
def result_file(run_dir, case_id, group, repeat):
    return os.path.join(run_dir, case_id, "%s%d.json" % (group, repeat))


def load_result(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save_result(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _kb_titles(snippets):
    out = []
    for text in snippets or []:
        head = text.split("\n", 1)[0]
        out.append(head.replace("【知识库·", "").rstrip("】"))
    return out


def _commit():
    try:
        from embedeye import records
        return records.code_commit()
    except Exception:
        return ""


def run(client, kb, cases, run_dir, model=None, groups=GROUPS, repeats=3,
        force=False, out=print, max_failures=5):
    """跑评测，返回统计。失败不中断，连续失败 max_failures 次才停。"""
    stats = {"ran": 0, "resumed": 0, "skipped": 0, "failed": 0,
             "skipped_cases": [], "errors": [], "aborted": False}
    commit = _commit()
    fails = 0
    for case in cases:
        if case.get("synthetic"):
            stats["skipped_cases"].append((case["id"], "synthetic"))
            continue
        if not case["photo_bytes"]:
            stats["skipped_cases"].append((case["id"], "缺照片"))
            stats["skipped"] += len(groups) * repeats
            continue
        for group in groups:
            if group == "C" and not case["serial_text"]:
                stats["skipped"] += repeats
                continue
            for repeat in range(1, repeats + 1):
                path = result_file(run_dir, case["id"], group, repeat)
                if not force and os.path.isfile(path):
                    stats["resumed"] += 1
                    continue
                use_kb, serial = group_inputs(case, group)
                try:
                    result = pipeline.diagnose(
                        client, kb if use_kb else None, case["question"],
                        case["photo_bytes"], serial_text=serial, use_kb=use_kb,
                        history=(), model=model)
                except Exception as exc:                 # 网络/模型错误都记下来，后面续跑
                    stats["failed"] += 1
                    fails += 1
                    stats["errors"].append({"case": case["id"], "group": group,
                                            "repeat": repeat, "error": str(exc)[:300]})
                    out("失败 %s/%s#%d：%s" % (case["id"], group, repeat, exc))
                    if fails >= max_failures:
                        stats["aborted"] = True
                        out("连续失败 %d 次，先停下，检查网络或 Key 后重跑" % fails)
                        return stats
                    continue
                fails = 0
                _save_result(path, {
                    "case": case["id"],
                    "group": group,
                    "repeat": repeat,
                    "question": case["question"],
                    "model": result.model,
                    "commit": commit,
                    "when": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "elapsed_s": round(result.elapsed_s, 2),
                    "input": {
                        "photo": True,
                        "kb": _kb_titles(result.kb_snippets),
                        "serial_chars": result.serial_chars,
                    },
                    "raw": result.raw_response,
                    "answer": {
                        "conclusion": result.answer.conclusion,
                        "causes": list(result.answer.causes),
                        "steps": list(result.answer.steps),
                        "oral": result.answer.oral,
                    },
                })
                stats["ran"] += 1
                out("%s/%s#%d  %.1fs  %d 字"
                    % (case["id"], group, repeat, result.elapsed_s, len(result.raw_response)))
    return stats


# ---------------------------------------------------------------- 盲评
def collect_results(run_dir):
    """返回 {(用例, 组, 轮次): 结果}。"""
    results = {}
    if not os.path.isdir(run_dir):
        return results
    for case_id in sorted(os.listdir(run_dir)):
        sub = os.path.join(run_dir, case_id)
        if not os.path.isdir(sub):
            continue
        for name in sorted(os.listdir(sub)):
            if not name.endswith(".json"):
                continue
            rec = load_result(os.path.join(sub, name))
            if not rec or "group" not in rec:
                continue
            results[(rec["case"], rec["group"], int(rec.get("repeat", 1)))] = rec
    return results


def _write_csv(path, header, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def build_blind(results, run_dir, out=print):
    """同一用例同一轮的三份答案打乱编号；组名只写进 key 文件。"""
    per = {}
    for (case_id, group, repeat), rec in results.items():
        per.setdefault((case_id, repeat), {})[group] = rec
    rows, keys, incomplete = [], [], []
    for (case_id, repeat) in sorted(per):
        got = per[(case_id, repeat)]
        if sorted(got) != sorted(GROUPS):
            incomplete.append((case_id, repeat, sorted(got)))
            continue
        order = list(GROUPS)
        random.Random("%s:%s:%s" % (run_dir, case_id, repeat)).shuffle(order)
        for index, group in enumerate(order, 1):
            rows.append([case_id, repeat, index, got[group].get("raw", ""), "", "", "", ""])
            keys.append([case_id, repeat, index, group])

    blind_path = os.path.join(run_dir, "blind.csv")
    key_path = os.path.join(run_dir, "blind.key.csv")
    _write_csv(blind_path, BLIND_COLUMNS, rows)
    _write_csv(key_path, KEY_COLUMNS, keys)
    out("盲评表：%s（%d 份答案）" % (blind_path, len(rows)))
    out("对照表：%s（打分时不要打开）" % key_path)
    if incomplete:
        out("三组不齐，没进盲评表：%s"
            % "、".join("%s#%d 只有 %s" % (c, r, "/".join(g)) for c, r, g in incomplete))
    return blind_path, key_path, incomplete


def read_scores(blind_path, key_path):
    """把填好的盲评表还原成 {(组, 指标): [分数]}。空着的格子不算。"""
    key = {}
    with open(key_path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            key[(row["用例"], row["轮次"], row["答案编号"])] = row["组"]
    scores = {}
    with open(blind_path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            group = key.get((row["用例"], row["轮次"], row["答案编号"]))
            if not group:
                continue
            for offset, metric in enumerate(METRICS):
                cell = (row.get(BLIND_COLUMNS[4 + offset]) or "").strip()
                if not cell:
                    continue
                try:
                    value = float(cell)
                except ValueError:
                    continue
                scores.setdefault((group, metric), []).append(value)
    return scores


def summarize(scores, out=print):
    out("组  " + "  ".join("%s(人数)" % m for m in METRICS))
    for group in GROUPS:
        cells = []
        for metric in METRICS:
            values = scores.get((group, metric), [])
            cells.append("%.2f(%d)" % (sum(values) / len(values), len(values)) if values else "-")
        out("%s   %s" % (group, "      ".join(cells)))
    missing = [g for g in GROUPS if not any((g, m) in scores for m in METRICS)]
    if missing:
        out("还没打分：%s" % "、".join(missing))


# ---------------------------------------------------------------- 报告
def build_report(run_dir, out=print):
    """只汇总过程数据，不含质量分。"""
    results = collect_results(run_dir)
    lines = ["# EmbedEye 三组对比评测报告", "",
             "生成时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
             "结果目录：`%s`" % os.path.basename(os.path.normpath(run_dir)), ""]

    if not results:
        lines += ["还没有任何结果，先跑 `python tools/eval.py run`。", ""]
    else:
        cases = sorted({k[0] for k in results})
        model = next(iter(results.values())).get("model", "")
        lines += ["- 模型：`%s`" % model,
                  "- 用例数：%d（%s）" % (len(cases), "、".join(cases)),
                  "- 完成调用：%d 次" % len(results), ""]

        lines += ["## 每组的过程数据", "",
                  "| 组 | 说明 | 调用数 | 平均耗时 | 平均回答字数 | 知识库命中 | 串口字符 |",
                  "|---|---|---|---|---|---|---|"]
        for group in GROUPS:
            recs = [r for (c, g, n), r in sorted(results.items()) if g == group]
            if not recs:
                lines.append("| %s | %s | 0 | - | - | - | - |" % (group, GROUP_DESC[group]))
                continue
            kb_hits = [len(r.get("input", {}).get("kb") or []) for r in recs]
            serial = [r.get("input", {}).get("serial_chars", 0) for r in recs]
            lines.append("| %s | %s | %d | %.1fs | %d | %.1f | %.0f |" % (
                group, GROUP_DESC[group], len(recs),
                sum(r.get("elapsed_s", 0) for r in recs) / len(recs),
                sum(len(r.get("raw", "")) for r in recs) / len(recs),
                sum(kb_hits) / len(kb_hits),
                sum(serial) / len(serial)))
        lines.append("")

        lines += ["## 每用例完成情况", "", "| 用例 | A | B | C |", "|---|---|---|---|"]
        for case_id in cases:
            cells = []
            for group in GROUPS:
                n = sum(1 for (c, g, r) in results if c == case_id and g == group)
                cells.append(str(n))
            lines.append("| %s | %s |" % (case_id, " | ".join(cells)))
        lines.append("")

    lines += ["## 质量分", "",
              "本报告不包含质量分，也不替人判断对错。",
              "盲评表用 `python tools/eval.py sheet %s` 生成，人工打分后用 "
              "`python tools/eval.py score` 汇总。" % os.path.basename(os.path.normpath(run_dir)),
              ""]

    path = os.path.join(run_dir, "report.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    out("报告：%s" % path)
    return path


# ---------------------------------------------------------------- 命令
def _make_client():
    from pcamp.config import load
    from pcamp.map_api import MapClient
    cfg = load()
    return cfg, MapClient(cfg)


def cmd_run(args):
    cases = load_cases()
    if args.only:
        wanted = {s.strip().upper() for s in args.only.split(",") if s.strip()}
        cases = [c for c in cases if c["id"].upper() in wanted]
    groups = tuple(args.groups.upper())
    if not groups or any(g not in GROUPS for g in groups):
        raise SystemExit("--groups 只能是 A/B/C 的任意组合")

    checks = plan(cases, groups, args.repeats)
    useful = [(c, g, n) for c, g, n in checks
              if not c["synthetic"] and c["photo_bytes"] and (g != "C" or c["serial_text"])]
    print("计划：%d 个用例 × %s 组 × %d 次，可跑 %d 次调用"
          % (len(cases), "".join(groups), args.repeats, len(useful)))
    for case in cases:
        if case["synthetic"]:
            print("  跳过 %s：标了 synthetic" % case["id"])
        elif not case["photo_bytes"]:
            print("  跳过 %s：缺照片" % case["id"])
        elif not case["serial_text"]:
            print("  %s 缺串口：只跑 A/B，C 组跳过" % case["id"])
    if args.dry_run:
        return 0
    if not useful:
        print("没有可跑的调用：先按 testcases/README.md 采集照片和串口")
        return 1

    cfg, client = _make_client()
    if not client.key:
        print("没有 API Key：先设置环境变量 MODELBEST_API_KEY（或写入 config.json）")
        return 2
    run_dir = args.out or os.path.join(EVAL_DIR, "run-" + time.strftime("%Y%m%d_%H%M%S"))
    os.makedirs(run_dir, exist_ok=True)
    print("结果目录：%s" % run_dir)

    stats = run(client, KnowledgeBase(KB_DIR), cases, run_dir,
                model=cfg.get("ee_model"), groups=groups, repeats=args.repeats,
                force=args.force)
    print("跑完 %d，跳过已有 %d，跳过缺数据 %d，失败 %d"
          % (stats["ran"], stats["resumed"], stats["skipped"], stats["failed"]))
    build_report(run_dir)
    print("下一步：python tools/eval.py sheet %s" % run_dir)
    return 0 if stats["failed"] == 0 and not stats["aborted"] else 1


def cmd_sheet(args):
    results = collect_results(args.run)
    if not results:
        print("目录里没有结果：%s" % args.run)
        return 1
    build_blind(results, args.run)
    return 0


def cmd_score(args):
    scores = read_scores(args.blind, args.key)
    if not scores:
        print("盲评表还没有分数，先人工打分（1-5 分，空着表示没评）")
        return 1
    summarize(scores)
    return 0


def cmd_report(args):
    if not os.path.isdir(args.run):
        print("找不到结果目录：%s" % args.run)
        return 1
    build_report(args.run)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="EmbedEye 三组对比评测")
    sub = parser.add_subparsers(dest="cmd")

    p_run = sub.add_parser("run", help="跑评测并生成报告")
    p_run.add_argument("--repeats", type=int, default=3, help="每个用例每组跑几次（默认 3）")
    p_run.add_argument("--groups", default="ABC", help="要跑的组（默认 ABC）")
    p_run.add_argument("--only", default="", help="只跑这些用例，逗号分隔，如 F01,N01")
    p_run.add_argument("--out", default="", help="结果目录（默认 eval/run-<时间>）")
    p_run.add_argument("--dry-run", action="store_true", help="只列计划，不请求模型")
    p_run.add_argument("--force", action="store_true", help="已有结果也重跑")

    p_sheet = sub.add_parser("sheet", help="生成打乱顺序的盲评表")
    p_sheet.add_argument("run", help="结果目录")

    p_score = sub.add_parser("score", help="汇总人工打分")
    p_score.add_argument("blind", help="填好的 blind.csv")
    p_score.add_argument("key", help="对应的 blind.key.csv")

    p_report = sub.add_parser("report", help="重新生成报告")
    p_report.add_argument("run", help="结果目录")

    args = parser.parse_args(argv)
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "sheet":
        return cmd_sheet(args)
    if args.cmd == "score":
        return cmd_score(args)
    if args.cmd == "report":
        return cmd_report(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
