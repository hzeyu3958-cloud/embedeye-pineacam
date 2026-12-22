"""T7-2 指着问：手指着一个元件问“这是什么、接哪”，要认元件、读丝印、说接法。

关键是不能抢走已有意图：问报错、问代码、问接线怎么接，原来归谁还归谁。
"""
from embedeye import pipeline, router
from support import FakeClient


def test_finger_question_goes_to_identify():
    for question in ("这是什么、接哪", "这个元件是什么", "手指着的这个是啥", "帮我认一下这个器件"):
        assert router.classify(question)[0] == "identify", question


def test_identify_keeps_the_image():
    _intent, info = router.classify("这是什么、接哪")
    assert info["image"] is True


def test_existing_intents_do_not_move():
    assert router.classify("帮我看看这个接线有没有问题")[0] == "wiring"
    assert router.classify("这个怎么接")[0] == "wiring"
    assert router.classify("这个报错是什么意思")[0] == "error"
    assert router.classify("解释一下这段代码")[0] == "code"
    assert router.classify("下一步该做什么")[0] == "guide"
    assert router.classify("把今天的内容整理成笔记")[0] == "notes"


def test_tidying_up_wiring_is_not_a_note():
    """单说“整理”不是笔记：这句问的是接线，而笔记这一路不发照片。"""
    assert router.classify("帮我整理一下这几根线怎么接")[0] == "wiring"


def test_identify_does_not_steal_when_the_other_word_comes_first():
    """排除词写在触发词前面也要拦住：排除词得对整句单独判一次。"""
    assert router.classify("帮我看看这段代码里的这个元件是什么")[0] == "code"
    assert router.classify("报错那一行指的这个器件是什么")[0] == "error"
    assert router.classify("这个元件是什么")[0] == "identify"


def test_identify_prompt_follows_the_finger_and_reads_the_silkscreen():
    client = FakeClient()
    result = pipeline.diagnose(client, None, "这是什么、接哪", b"\xff\xd8photo\xff\xd9")
    assert result.intent == "identify"
    assert result.used_image
    text = result.messages[1]["content"]
    assert "手指" in text
    assert "丝印" in text
    assert "看不清" in text


def test_identify_still_sends_the_photo():
    client = FakeClient()
    pipeline.diagnose(client, None, "这是什么、接哪", b"\xff\xd8photo\xff\xd9")
    assert client.images == [True]
