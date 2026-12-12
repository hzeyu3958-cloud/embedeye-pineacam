"""意图识别：规则匹配，不调用模型。

实测 MAP 上的小文本模型（MiniCPM5-2B / 15B-A2.5B）做分类不稳定：JSON 合格率 3/7 和 1/7，
function call 都只有 2/7。而提问本身就是短句、领域词很集中，规则匹配又快又确定。
判断“怎么答”交给强版视觉模型在同一次调用里完成。
"""
import re

INTENTS = {
    "notes":    {"label": "学习笔记", "image": False},
    "error":    {"label": "报错分析", "image": True},
    "freertos": {"label": "FreeRTOS 调试", "image": True},
    "code":     {"label": "代码解释", "image": True},
    "wiring":   {"label": "接线检查", "image": True},
    "guide":    {"label": "步骤引导", "image": True},
    "other":    {"label": "一般提问", "image": True},
}

# 顺序即优先级（先匹配先得）
RULES = [
    ("notes", r"笔记|整理|总结一下|归纳|复习|记下来"),
    ("error", r"报错|错误|error|warning|警告|undefined|hard\s*fault|编译不过|编译失败|链接|异常|卡死|死机|崩"),
    ("freertos", r"freertos|rtos|任务|信号量|队列|优先级|调度|互斥|死锁|osthread|vtask|osdelay|内核"),
    ("code", r"代码|函数|这段|这个程序|什么意思|指针|宏定义|结构体|解释|看懂"),
    ("wiring", r"接线|电路|杜邦|面包板|引脚|gpio|vcc|gnd|电源|电阻|怎么接|接法|亮不|不亮|没反应|无输出|不工作|没反应|检查.*线|焊接|短路"),
    ("guide", r"下一步|怎么做|步骤|如何|怎样|怎么实现|实验|流程|从零|开始|教我|带我"),
]

FOCUS = {
    # 每类问题让模型重点看什么
    "wiring": "重点是接线：电源与地、引脚顺序、限流电阻、极性、杜邦线和面包板的插孔位置。看不清的连接要明说看不清，并告诉用户把镜头对准哪里。",
    "error": "重点是画面里的报错文字：逐字读出关键报错行，解释含义，定位到是编译、链接还是运行阶段的问题。",
    "code": "重点是画面里的代码：先说这段代码整体在做什么，再按行解释关键语句（指针、结构体、强制类型转换、位运算、宏定义等）。",
    "freertos": "重点是任务创建、优先级、阻塞延时、栈大小、调度器启动、中断里用的 API 这些维度。",
    "guide": "按“接线 → CubeMX 配置 → 编写代码 → 下载验证”的顺序给步骤，每一步具体到点什么、接哪里。",
    "other": "先说明画面里能看到的硬件、屏幕或代码，再按“电源与接线、引脚与外设配置、通信、程序逻辑”的顺序给排查步骤。",
}


def classify(question):
    """返回 (intent, intent_info)。"""
    q = (question or "").lower()
    for intent, pattern in RULES:
        if re.search(pattern, q):
            return intent, INTENTS[intent]
    return "other", INTENTS["other"]
