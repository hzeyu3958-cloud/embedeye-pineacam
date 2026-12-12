"""T0-6：答案解析不能破坏 C 代码（*p、p->len、#include <stdio.h>、for(;;)）。"""
from embedeye import answer


RAW = """【结论】
指针没指向有效内存，读 p->len 时就崩了。
【可能原因】
*p 越界写入；p->len 为 0 导致循环不结束；结构体指针强制转换写错
【检查步骤】
1. 在出问题的地方打印 p->len，确认不是 0
2. 检查 #include <stdio.h> 是否真的包含进来了
3. 把 for(;;) 循环里加一句打印，看最后一次运行到哪
【口播】
先打印 p->len 看它是不是 0
"""


def test_c_code_preserved():
    a = answer.parse(RAW)
    assert "p->len" in a.conclusion
    assert len(a.causes) == 3, a.causes
    assert "*p" in a.causes[0]
    assert "p->len" in a.causes[1]
    assert a.steps[0].startswith("在出问题的地方打印 p->len")
    assert "#include <stdio.h>" in a.steps[1]
    assert "for(;;)" in a.steps[2]
    assert a.oral == "先打印 p->len 看它是不是 0"


def test_semicolons_inside_code_do_not_split():
    a = answer.parse("【检查步骤】\n1. 写 for(;;){} 死循环\n2. 打印 p->len;\n3. 结束")
    assert len(a.steps) == 3, a.steps
    assert "for(;;){}" in a.steps[0]


def test_markdown_still_cleaned():
    a = answer.parse("【结论】\n**缺少库**：没把 `gpio.c` 加进工程\n【检查步骤】\n1. 打开 ### 文件树")
    assert a.conclusion == "缺少库：没把 gpio.c 加进工程"
    assert a.steps[0] == "打开 文件树"


def test_steps_only_split_by_number():
    a = answer.parse("【检查步骤】\n1. 检查接线；再看电源\n2. 重新编译")
    assert len(a.steps) == 2
    assert a.steps[0] == "检查接线；再看电源"


def test_plain_answer_still_parsed():
    a = answer.parse("看起来是链接错误。\n1. 加文件\n2. 重新编译")
    assert a.conclusion.startswith("看起来是链接错误")
    assert a.steps == ["加文件", "重新编译"]
