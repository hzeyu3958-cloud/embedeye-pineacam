"""T7-1 整板体检：先说“帮我检查一下这块板”，依次查串口、启动日志、灯和屏幕，出一份四项结果。

本地能测的（串口有没有数据、boot 行、oled 返回值、led 翻转）先在电脑上判，
照片里灯亮不亮、屏幕有没有显示交给模型。四步都做完才给结论。
"""
import pytest

from embedeye import pipeline, router
from support import FakeClient, wait_until, write_jpeg

BOOT_OK = """[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200
[dbg] i2c1 ok, oled addr=0x3C
[dbg] oled init ret=0
[dbg] oled fill ret=0
[dbg] led=1 key=1
[dbg] led=0 key=1
[dbg] led=1 key=1"""

HARDFAULT = """[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200
[dbg] oled init ret=0
[fault] HardFault
[fault] CFSR=0x00008200 HFSR=0x40000000 BFAR=0xFFFFFFF0"""

OLED_TIMEOUT = """[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200
[dbg] i2c1 ok, oled addr=0x3C
[dbg] oled init ret=0
[dbg] oled fill ret=3
[dbg] led=1 key=1"""

# 板子先出过故障，按了复位之后恢复正常：旧日志还在缓冲里，但已经不能算了
REBOOTED = HARDFAULT + "\n" + BOOT_OK

CHECKUP_REPLY = """【结论】这块板基本正常，串口和屏幕都在工作。
【体检结果】串口：正常，读到 6 行日志，波特率 115200；启动日志：正常，SYSCLK 72MHz，没有异常；指示灯：正常，日志里 led=1 和 led=0 在翻转，照片里外接灯是亮的；屏幕：正常，oled fill ret=0，照片里屏幕有显示
【建议】1. 继续跑示例程序，按一下按键看日志有没有变化。2. 想确认屏幕再拍一张正对 OLED 的照片。
【口播】板子基本正常，串口和屏幕都在工作。"""


class FakeSerial:
    """替身串口：只给快照和信息，不碰真设备。"""

    def __init__(self, text, info=None):
        self.text = text
        self._info = {"ok": True, "baud": 115200, "switched": False, "error": ""}
        if info:
            self._info.update(info)

    def snapshot(self):
        return self.text

    def full_snapshot(self):
        return self.text

    def info(self):
        return dict(self._info)


def _items(text, info=None):
    return {name: (state, detail) for name, state, detail in pipeline.checkup(text, info).items}


# ---------------------------------------------------------------- 路由
def test_board_check_goes_to_checkup():
    intent, info = router.classify("帮我检查一下这块板")
    assert intent == "checkup"
    assert info["image"] is True


def test_checkup_is_not_hijacked_by_other_intents():
    assert router.classify("下一步该做什么")[0] == "guide"
    assert router.classify("帮我看看这个接线有没有问题")[0] == "wiring"


def test_board_questions_about_wiring_stay_wiring():
    # 评测用例 N01 的问法，体检不能把它抢走，否则 A/B/C 三组对比就不是同一份数据了
    assert router.classify("帮我看一下这块板子和接线有没有问题，我第一次做这个实验。")[0] == "wiring"
    assert router.classify("这块板子接好之后不工作，帮我看看接线有没有问题？")[0] == "wiring"


def test_checkup_never_takes_a_wiring_question():
    """体检提示词只让模型看灯和屏幕，接线根本不查，还可能触发复位。"""
    for question in ("检查一下这块板子接线有没有问题", "查一下这块板子的电路", "测一下这块板引脚",
                     "检查一下这块板怎么接"):
        assert router.classify(question)[0] == "wiring", question


# ---------------------------------------------------------------- 本地判定
def test_four_items_are_checked_in_order():
    seen = []
    pipeline.checkup(BOOT_OK, {}, on_stage=seen.append)
    assert seen == ["查串口…", "查启动日志…", "看指示灯…", "看屏幕…"]


def test_checkup_returns_four_named_items():
    report = pipeline.checkup(BOOT_OK, {})
    assert [name for name, _state, _detail in report.items] == ["串口", "启动日志", "指示灯", "屏幕"]


def test_normal_board_is_not_reported_as_a_fault():
    items = _items(BOOT_OK, {"baud": 115200})
    assert items["串口"][0] == "正常"
    assert "115200" in items["串口"][1]
    assert items["启动日志"][0] == "正常"
    assert "72" in items["启动日志"][1]
    # 灯和屏幕要看照片，本地不能替照片下结论
    assert items["指示灯"][0] == "待看图确认"
    assert items["屏幕"][0] == "待看图确认"


def test_missing_serial_is_not_called_normal():
    items = _items("", None)
    assert items["串口"][0] == "未启用"
    assert items["启动日志"][0] != "正常"
    assert items["屏幕"][0] != "正常"


def test_empty_serial_with_probe_running_is_a_fault():
    items = _items("", {"ok": False, "baud": 115200, "error": ""})
    assert items["串口"][0] == "异常"
    assert "没有收到" in items["串口"][1]


def test_hardfault_marks_the_boot_log_bad():
    items = _items(HARDFAULT)
    assert items["启动日志"][0] == "异常"
    assert "HardFault" in items["启动日志"][1]


def test_oled_timeout_marks_the_screen_bad():
    items = _items(OLED_TIMEOUT)
    assert items["屏幕"][0] == "异常"
    assert "超时" in items["屏幕"][1] or "ret=3" in items["屏幕"][1]


def test_garbled_serial_is_a_fault():
    items = _items("\ufffd" * 80, {"ok": True, "baud": 115200})
    assert items["串口"][0] == "异常"
    assert "波特率" in items["串口"][1]


def test_led_log_is_reported_as_evidence():
    items = _items(BOOT_OK)
    assert "led" in items["指示灯"][1]


# ---------------------------------------------------------------- 缓冲滚掉之后
def test_checkup_reads_the_whole_buffer_not_just_the_tail():
    """固件每秒打 50 个字符：35 秒后启动日志就滚出 1500 字符的截断了。"""
    text = BOOT_OK + "\n[dbg] led=1 key=1\n" * 200
    assert len(pipeline.serial_excerpt(text)) == pipeline.SERIAL_LIMIT
    items = _items(text, {"baud": 115200})
    assert items["启动日志"][0] == "正常"
    assert "72" in items["启动日志"][1]


def test_oled_error_at_the_start_survives_a_long_run():
    """oled init 在启动头几行：滚出去之后体检不能改口说“没有 oled 日志”。"""
    text = ("[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200\n"
            "[dbg] oled init ret=1\n" + "[dbg] led=1 key=1\n" * 300)
    items = _items(text, {"baud": 115200})
    assert items["屏幕"][0] == "异常"
    assert "ret=1" in items["屏幕"][1]


# ---------------------------------------------------------------- 停发之后
def test_a_port_that_stopped_sending_is_not_called_normal():
    """拔掉串口线后缓冲里还是旧日志：不能拿它说“现在正常”。"""
    items = _items(BOOT_OK, {"baud": 115200, "idle_s": 5.0})
    assert items["串口"][0] != "正常"
    assert "5 秒没有新数据" in items["串口"][1]
    assert items["启动日志"][0] != "正常"


def test_an_old_fault_is_still_reported_when_the_port_goes_silent():
    """停发不掩盖真故障：板子停在 HardFault 之后本来就不再有输出。"""
    items = _items(HARDFAULT, {"baud": 115200, "idle_s": 5.0})
    assert items["启动日志"][0] == "异常"
    assert "HardFault" in items["启动日志"][1]


# ---------------------------------------------------------------- 复位之后的旧日志
def test_hardfault_before_the_last_boot_is_ignored():
    """旧日志里留着 HardFault，板子复位后已经正常，体检不能再报异常。"""
    items = _items(REBOOTED, {"baud": 115200})
    assert items["启动日志"][0] == "正常"
    assert "HardFault" not in items["启动日志"][1]


def test_screen_timeout_before_the_last_boot_is_ignored():
    """上一次会话里 oled ret=3，复位后 ret=0，屏幕不能被判成异常。"""
    items = _items(OLED_TIMEOUT + "\n" + BOOT_OK, {"baud": 9600})
    assert items["屏幕"][0] == "待看图确认"


def test_garbled_old_session_does_not_poison_the_serial_item():
    """上一次会话是乱码，复位后恢复正常：串口项要按新会话判。"""
    items = _items("\ufffd" * 80 + "\n" + BOOT_OK, {"baud": 115200})
    assert items["串口"][0] == "正常"


def test_without_any_boot_line_the_whole_log_is_used():
    """目标板不打印 [boot] 时，不能把整段日志丢掉。"""
    items = _items("[dbg] led=1 key=1\n[dbg] led=0 key=1\n[fault] HardFault", {"baud": 115200})
    assert items["启动日志"][0] == "异常"


# ---------------------------------------------------------------- 提示词与解析
def test_checkup_prompt_carries_local_evidence_and_asks_for_four_items():
    client = FakeClient(reply=CHECKUP_REPLY)
    result = pipeline.diagnose(client, None, "帮我检查一下这块板",
                               b"\xff\xd8photo\xff\xd9", serial_text=BOOT_OK, serial_info={})
    assert result.intent == "checkup"
    system, user = result.messages
    assert "体检" in system["content"]
    assert "【体检数据】" in user["content"]
    for name in ("串口", "启动日志", "指示灯", "屏幕"):
        assert name in user["content"]
    assert result.answer.causes and result.answer.causes[0].startswith("串口")


def test_checkup_does_not_search_the_knowledge_base(tmp_path):
    class CountingKB:
        def __init__(self):
            self.queries = []

        def search(self, query, limit=2, budget=520):
            self.queries.append(query)
            return ["【知识库·不该出现】\n体检不需要检索"]

    kb = CountingKB()
    pipeline.diagnose(FakeClient(reply=CHECKUP_REPLY), kb, "帮我检查一下这块板",
                      b"\xff\xd8p\xff\xd9", serial_text=BOOT_OK)
    assert kb.queries == []


# ---------------------------------------------------------------- 板端
def test_board_checkup_shows_four_items_and_saves_a_record(app, tmp_path):
    app.auto_image = str(write_jpeg(tmp_path / "board.jpg"))
    app.serial = FakeSerial(BOOT_OK)
    app.client = FakeClient(reply=CHECKUP_REPLY)

    app.begin_question("帮我检查一下这块板")
    assert wait_until(lambda: not app.busy and app.answer is not None, 3.0)

    assert app.intent == "checkup"
    texts = [text for text, _color, _scale in app.result_items()]
    assert "体检结果" in texts
    assert any(text.startswith("· 串口：正常") for text in texts)
    assert any(text.startswith("· 屏幕：正常") for text in texts)

    saved = list((tmp_path / "data" / "records").glob("*/meta.json"))
    assert saved, "体检也要留下记录"
    assert "checkup" in saved[0].read_text(encoding="utf-8")
