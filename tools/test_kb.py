"""在电脑上自测知识库检索、意图路由、答案解析（不依赖板子和网络）。

用法：python tools/test_kb.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "apps", "embedeye"))

from embedeye import answer, kb, router  # noqa: E402

KB_DIR = os.path.join(ROOT, "apps", "embedeye", "kb")
k = kb.KnowledgeBase(KB_DIR)
print(f"知识库：{len(k.sections)} 个条目\n")

EXPECT = [
    ("帮我看看这个LED接线有没有问题", "LED 不亮"),
    ("这个 undefined reference 是什么意思", "undefined reference"),
    ("为什么我的任务一直不运行", "任务不运行"),
    ("我要做按键控制LED，下一步干什么", "按键控制 LED"),
    ("OLED 屏幕不亮是怎么回事", "OLED"),
    ("串口打印出来全是乱码", "串口"),
    ("按一下按键触发了好几次", "按键"),
    ("上传程序一直显示 Connecting", "上传失败"),
    ("一开WiFi板子就重启", "欠压"),
    ("数码管显示有重影", "数码管"),
    ("51 定时器计时不准", "定时器初值"),
    ("中断里调用 xQueueSend 就死机", "FromISR"),
    ("任务创建返回失败了", "任务栈"),
    ("undefined reference to SystemInit", "undefined reference"),
    ("把刚才的问题整理成笔记", None),
    ("今天天气怎么样", None),
]
hit = 0
for q, want in EXPECT:
    intent, _ = router.classify(q)
    found = k.search(q, limit=2)
    titles = [s.split("】")[0].strip("【知识库·") for s in found]
    ok = want is None or any(want.lower() in t.lower() for t in titles)
    hit += ok
    print(f"{'OK ' if ok else '-- '} [{intent:8}] {q[:22]:<24} -> {titles}")
print(f"\n检索命中 {hit}/{len(EXPECT)}")

print("\n答案解析：")
sample = ("【结论】\n这是一个链接错误。\n【可能原因】\n1. **缺少库**：没加源文件\n2. 头文件路径错误\n"
          "【检查步骤】\n1. 检查文件树\n2. 重新 Build\n3. 清理后重试\n【口播】\n这是链接错误，先看 `gpio.c` 有没有加进工程。")
a = answer.parse(sample)
print(" 结论:", a.conclusion, "\n 原因:", a.causes, "\n 步骤:", a.steps, "\n 口播:", a.oral)
bad = "看起来是链接错误。\n1. 加文件\n2. 重新编译"
b = answer.parse(bad)
print(" 无标记退路 -> 结论:", b.conclusion, "步骤:", b.steps)
msgs = answer.build_messages("这个报错是什么意思", "报错分析", router.FOCUS["error"], k.search("undefined reference"), [], True)
print(" 提示词长度:", sum(len(m["content"]) for m in msgs), "字符")
