"""T5：三组对比评测、断点续跑、盲评表和报告。

测试用临时 testcases 目录，不碰仓库里真实的 12 个用例（它们需要人工采集照片和串口）。
"""
import csv
import importlib.util
import os
from pathlib import Path

import pytest
import yaml

from support import ANSWER_OK, write_jpeg

ROOT = Path(__file__).resolve().parents[1]


def _load_eval():
    path = os.path.join(str(ROOT), "tools", "eval.py")
    spec = importlib.util.spec_from_file_location("ee_eval", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def ev():
    return _load_eval()


class RecClient:
    """记下每次请求的客户端，问题里带一点字母。"""

    key = "sk-secret-do-not-record"

    def __init__(self):
        self.calls = []

    def complete(self, model, messages, max_tokens=600, images=None):
        self.calls.append({"model": model, "messages": [dict(m) for m in messages],
                           "images": images})
        return ANSWER_OK.format(word="演示")


class FakeKB:
    def search(self, query, limit=2, budget=520):
        return ["【知识库·测试条目】\n时钟没开，检查 APB2ENR"]


def make_case(root, case_id, group="fault", photo=True, serial=True, synthetic=False):
    directory = Path(root) / case_id
    directory.mkdir()
    case = {
        "id": case_id, "group": group, "fault_id": 0,
        "title": case_id + " 的标题",
        "question": "这块板子接好之后不工作，帮我看看接线有没有问题？",
        "root_cause": "测试用", "acceptable_points": ["一", "二"],
        "injection": "无", "wiring": "无", "serial_expected": "能",
        "photo": "photo.jpg", "serial": "serial.txt",
    }
    if synthetic:
        case["synthetic"] = True
    with open(directory / "case.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(case, f, allow_unicode=True)
    if photo:
        write_jpeg(directory / "photo.jpg")
    if serial:
        (directory / "serial.txt").write_text("[boot] ok\r\n[dbg] led=1\r\n", encoding="utf-8")
    return directory


@pytest.fixture
def cases_dir(tmp_path):
    root = tmp_path / "testcases"
    root.mkdir()
    make_case(root, "F01")
    make_case(root, "F02")
    make_case(root, "N01", group="negative", serial=False)
    return root


def _quiet(*_a, **_k):
    pass


# ---------------------------------------------------------------- 计划
def test_real_cases_plan_has_108_calls(ev):
    cases = ev.load_cases()
    assert len(cases) == 12
    assert len(ev.plan(cases)) == 12 * 3 * 3


def test_group_inputs(ev, cases_dir):
    cases = {c["id"]: c for c in ev.load_cases(str(cases_dir))}
    assert ev.group_inputs(cases["F01"], "A") == (False, "")
    assert ev.group_inputs(cases["F01"], "B") == (True, "")
    use_kb, serial = ev.group_inputs(cases["F01"], "C")
    assert use_kb and serial.startswith("[boot]")


def test_missing_serial_is_declared(ev, cases_dir):
    cases = {c["id"]: c for c in ev.load_cases(str(cases_dir))}
    assert cases["N01"]["missing"] == ["serial"]
    assert cases["F01"]["missing"] == []


# ---------------------------------------------------------------- 跑
def test_run_writes_results_and_resumes(ev, cases_dir, tmp_path):
    cases = ev.load_cases(str(cases_dir))
    run_dir = str(tmp_path / "run")
    first = ev.run(RecClient(), FakeKB(), cases, run_dir, model="m", out=_quiet)
    assert first["ran"] == 2 * 3 * 3 + 1 * 2 * 3      # N01 没有 C 组
    assert first["skipped"] == 3
    assert first["failed"] == 0

    payload = ev.load_result(ev.result_file(run_dir, "F01", "C", 2))
    assert payload["raw"]
    assert payload["input"]["serial_chars"] > 0
    assert payload["input"]["kb"] == ["测试条目"]

    second = ev.run(RecClient(), FakeKB(), cases, run_dir, model="m", out=_quiet)
    assert second["ran"] == 0
    assert second["resumed"] == first["ran"]


def test_a_group_gets_no_knowledge_and_no_serial(ev, cases_dir, tmp_path):
    cases = [c for c in ev.load_cases(str(cases_dir)) if c["id"] == "F01"]
    client = RecClient()
    ev.run(client, FakeKB(), cases, str(tmp_path / "r"), model="m", repeats=1, out=_quiet)

    assert len(client.calls) == 3
    texts = [call["messages"][-1]["content"] for call in client.calls]
    assert all(call["images"] for call in client.calls)          # 三组都带照片
    assert "【知识库·" not in texts[0] and "【串口】" not in texts[0]
    assert "【知识库·" in texts[1] and "【串口】" not in texts[1]
    assert "【知识库·" in texts[2] and "【串口】" in texts[2]


def test_synthetic_and_missing_photo_are_skipped(ev, cases_dir, tmp_path):
    make_case(cases_dir, "F03", synthetic=True)
    make_case(cases_dir, "F04", photo=False)
    cases = ev.load_cases(str(cases_dir))
    stats = ev.run(RecClient(), FakeKB(), cases, str(tmp_path / "r"),
                   model="m", repeats=1, out=_quiet)
    reasons = dict(stats["skipped_cases"])
    assert reasons == {"F03": "synthetic", "F04": "缺照片"}
    assert stats["ran"] == 3 + 3 + 2


def test_failures_are_counted_and_leave_no_result(ev, cases_dir, tmp_path):
    class Bad:
        key = "k"

        def complete(self, *a, **k):
            raise RuntimeError("网络断了")

    cases = [c for c in ev.load_cases(str(cases_dir)) if c["id"] == "F01"]
    run_dir = str(tmp_path / "r")
    stats = ev.run(Bad(), None, cases, run_dir, repeats=1, out=_quiet, max_failures=2)
    assert stats["failed"] == 2
    assert stats["aborted"]
    assert stats["errors"][0]["error"] == "网络断了"
    assert not os.path.exists(ev.result_file(run_dir, "F01", "A", 1))


def test_results_never_contain_the_api_key(ev, cases_dir, tmp_path):
    client = RecClient()
    assert client.key.startswith("sk-secret")
    run_dir = str(tmp_path / "r")
    ev.run(client, FakeKB(), ev.load_cases(str(cases_dir)), run_dir,
           model="m", repeats=1, out=_quiet)
    for base, _dirs, files in os.walk(run_dir):
        for name in files:
            with open(os.path.join(base, name), encoding="utf-8") as f:
                assert "sk-secret" not in f.read(), name


# ---------------------------------------------------------------- 盲评
def test_blind_sheet_hides_group_names(ev, cases_dir, tmp_path):
    cases = [c for c in ev.load_cases(str(cases_dir)) if c["id"] == "F01"]
    run_dir = str(tmp_path / "r")
    ev.run(RecClient(), FakeKB(), cases, run_dir, model="m", repeats=1, out=_quiet)

    blind, key, incomplete = ev.build_blind(ev.collect_results(run_dir), run_dir, out=_quiet)
    assert incomplete == []

    with open(key, encoding="utf-8-sig", newline="") as f:
        keyed = list(csv.DictReader(f))
    assert [row["组"] for row in keyed] and sorted(row["组"] for row in keyed) == ["A", "B", "C"]

    with open(blind, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        assert "组" not in reader.fieldnames
        rows = list(reader)
    assert [int(row["答案编号"]) for row in rows] == [1, 2, 3]
    assert [row["用例"] for row in rows] == ["F01"] * 3


def test_blind_sheet_skips_incomplete_case(ev, cases_dir, tmp_path):
    """N01 没有 C 组，三份答案不齐，不能进盲评表。"""
    run_dir = str(tmp_path / "r")
    ev.run(RecClient(), FakeKB(), ev.load_cases(str(cases_dir)), run_dir,
           model="m", repeats=1, out=_quiet)
    _blind, _key, incomplete = ev.build_blind(ev.collect_results(run_dir), run_dir, out=_quiet)
    assert incomplete and all(case == "N01" for case, _repeat, _groups in incomplete)


def _fill_sheet(path, scores):
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames
        rows = list(reader)
    for row in rows:
        for column, value in zip(fields[4:7], scores):
            row[column] = value
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def test_score_averages_only_filled_cells(ev, cases_dir, tmp_path):
    cases = [c for c in ev.load_cases(str(cases_dir)) if c["id"] == "F01"]
    run_dir = str(tmp_path / "r")
    ev.run(RecClient(), FakeKB(), cases, run_dir, model="m", repeats=1, out=_quiet)
    blind, key, _ = ev.build_blind(ev.collect_results(run_dir), run_dir, out=_quiet)

    empty = ev.read_scores(blind, key)
    assert empty == {}

    _fill_sheet(blind, ["4", "3", "5"])
    scores = ev.read_scores(blind, key)
    for group in ev.GROUPS:
        assert scores[(group, "定位准确")] == [4.0]
        assert scores[(group, "可执行")] == [3.0]
        assert scores[(group, "无编造")] == [5.0]


# ---------------------------------------------------------------- 报告
def test_report_counts_process_data_but_no_score(ev, cases_dir, tmp_path):
    cases = [c for c in ev.load_cases(str(cases_dir)) if c["id"] == "F01"]
    run_dir = str(tmp_path / "r")
    ev.run(RecClient(), FakeKB(), cases, run_dir, model="m", repeats=1, out=_quiet)
    path = ev.build_report(run_dir, out=_quiet)
    text = Path(path).read_text(encoding="utf-8")
    assert "不包含质量分" in text
    assert "| A | 只给照片 | 1 |" in text
    assert "| F01 | 1 | 1 | 1 |" in text


def test_dry_run_never_asks_for_a_key(ev, capsys):
    """真实用例还没采集照片，dry-run 应该直接退 0，不构造客户端。"""
    assert ev.main(["run", "--dry-run", "--only", "F01"]) == 0
    out = capsys.readouterr().out
    assert "F01" in out
    assert "缺照片" in out
