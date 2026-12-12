"""T4：故障集用例的完整性与防泄漏检查。

testcases/<编号>/case.yaml 是评测的固定输入。能进提示词的只有三样：
question、photo.jpg、serial.txt。编号、标题、根因、合格要点、注入方法都只能给人看，
否则模型等于提前看了答案。
"""
import os
import re

import pytest
import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CASES_DIR = os.path.join(ROOT, "testcases")

FAULTS = ["F%02d" % n for n in range(1, 11)]
NEGATIVES = ["N01", "N02"]
IDS = FAULTS + NEGATIVES

FIELDS = ["id", "group", "fault_id", "title", "question", "root_cause",
          "acceptable_points", "injection", "wiring", "serial_expected",
          "photo", "serial"]
SERIAL_EXPECT = ("能", "弱", "否")

# 提示词里不许出现的东西：编号、字段名、文件名
LEAK = r"\bF\d\d\b|\bN\d\d\b|FAULT_ID|fault_id|case\.yaml|root_cause|testcases/"


def _load(name):
    path = os.path.join(CASES_DIR, name, "case.yaml")
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.fixture(scope="module")
def cases():
    return {name: _load(name) for name in IDS}


def test_there_are_exactly_twelve_cases():
    found = sorted(n for n in os.listdir(CASES_DIR)
                   if os.path.isdir(os.path.join(CASES_DIR, n)))
    assert found == sorted(IDS), "目录和编号对不上：%s" % found


def test_each_case_has_all_fields(cases):
    for name, case in cases.items():
        missing = [f for f in FIELDS if f not in case]
        assert not missing, "%s 缺字段 %s" % (name, missing)
        assert case["id"] == name
        assert str(case["title"]).strip()
        assert str(case["injection"]).strip()
        assert str(case["wiring"]).strip()
        points = case["acceptable_points"]
        assert isinstance(points, list) and 2 <= len(points) <= 6, name
        assert all(str(p).strip() for p in points), name


def test_group_matches_id(cases):
    for name, case in cases.items():
        if name.startswith("F"):
            assert case["group"] == "fault", name
            assert case["fault_id"] == int(name[1:]), name
        else:
            assert case["group"] == "negative", name
            assert case["fault_id"] == 0, name


def test_serial_expectation_is_declared(cases):
    for name, case in cases.items():
        assert case["serial_expected"] in SERIAL_EXPECT, name
    # 接线类故障串口帮不上（F10）、只能间接提示（F02）；正常板子串口能说明情况
    assert cases["F10"]["serial_expected"] == "否"
    assert cases["F02"]["serial_expected"] == "弱"
    assert cases["N01"]["serial_expected"] == "能"
    assert cases["N02"]["serial_expected"] == "能"


def test_question_is_short_and_stable(cases):
    leak = re.compile(LEAK)
    for name, case in cases.items():
        q = case["question"]
        assert 8 <= len(q) <= 120, "%s 的问题太长或太短：%d 字" % (name, len(q))
        assert not leak.search(q), "%s 的问题里出现了编号/字段名：%s" % (name, q)


def test_question_does_not_leak_the_answer(cases):
    for name, case in cases.items():
        q = case["question"]
        assert case["title"] not in q, "%s 的问题里带了标题" % name
        assert case["root_cause"] not in q, "%s 的问题里带了根因" % name
        for point in case["acceptable_points"]:
            assert point not in q, "%s 的问题里带了合格要点：%s" % (name, point)


# 问题只能写肉眼看到的现象。串口内容属于 C 组的材料，写进问题里 A 组也能答对，
# 三组对比就没意义了。
SERIAL_WORDS = ("HardFault", "hardfault", "task overflow", "key pressed", "断言",
                "CFSR", "HFSR", "BFAR", "ret=", "乱码", "波特率", "key=", "led=",
                "打印", "0x3C", "0x3D")


def test_fault_questions_do_not_quote_the_serial_log(cases):
    for name, case in cases.items():
        if case["group"] != "fault":
            continue
        q = case["question"]
        for word in SERIAL_WORDS:
            assert word not in q, "%s 的问题里带了串口内容：%s" % (name, word)


def test_paths_stay_inside_the_case_directory(cases):
    for name, case in cases.items():
        for key in ("photo", "serial"):
            path = str(case[key]).replace("\\", "/")
            assert not os.path.isabs(path), "%s 的 %s 是绝对路径" % (name, key)
            parts = path.split("/")
            assert ".." not in parts, "%s 的 %s 跑出了用例目录" % (name, key)
            assert len(parts) == 1, "%s 的 %s 必须放在用例目录里" % (name, key)


def test_collected_files_are_not_empty():
    """数据文件由人工采集，可以暂时不存在；一旦存在就不能是空文件。"""
    for name in IDS:
        for fname in ("photo.jpg", "serial.txt"):
            path = os.path.join(CASES_DIR, name, fname)
            if os.path.exists(path):
                assert os.path.getsize(path) > 0, "%s 是空文件" % path


def test_readme_explains_how_to_collect():
    path = os.path.join(CASES_DIR, "README.md")
    assert os.path.isfile(path)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    for word in ("photo.jpg", "serial.txt", "synthetic", "A 组", "C 组", "不许补造"):
        assert word in text, "README 里没写 %s" % word
