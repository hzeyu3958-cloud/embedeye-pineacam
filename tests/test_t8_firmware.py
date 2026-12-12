"""T8：故障固件真编一遍，并核对 -Os 下 F07 的栈数组没被优化掉。

这里不 mock 编译器：能编过、编出来的汇编长什么样，只有 arm-none-eabi-gcc 说了算。
没装工具链时整组跳过（本地/CI 都不该因为缺工具链变红）。
"""
import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware"
ALL_IDS = [str(i) for i in range(12)]


def _load_check():
    path = os.path.join(str(ROOT), "tools", "fw_compile_check.py")
    spec = importlib.util.spec_from_file_location("ee_fwcheck", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def fw():
    module = _load_check()
    if not module.find_gcc():
        pytest.skip("没装 arm-none-eabi-gcc，跳过离线编译检查")
    return module


def test_every_fault_id_compiles(fw, capsys):
    """0..11 每个 FAULT_ID 都要编过；带警告也算失败（-Werror）。"""
    code = fw.main(["--ids"] + ALL_IDS)
    out = capsys.readouterr()
    assert code == 0, "编译检查失败：\n%s\n%s" % (out.out, out.err)


def test_f07_array_survives_optimization(fw, tmp_path):
    """F07 的核心是那个 64 字节数组真的落在栈上；-Os 下被删掉就不算故障。"""
    assert fw.check_overflow_array(fw.find_gcc(), tmp_path) == []


def test_the_check_can_actually_fail(fw, tmp_path):
    """反证：把 volatile 去掉，检查必须报错，否则上面那条等于没查。"""
    assert fw.knock_out_volatile(fw.find_gcc(), tmp_path) == []


def test_mx_init_are_declared_before_use():
    """缺 MX_*_Init 原型现在只是警告，新版 GCC 会直接报错。"""
    text = (FIRMWARE / "Src" / "main.c").read_text(encoding="utf-8")
    head = text.split("int main(void)", 1)[0]
    for name in ("MX_GPIO_Init", "MX_USART1_UART_Init", "MX_I2C1_Init"):
        assert "void %s(void);" % name in head, "%s 缺函数声明" % name


def test_f02_does_not_gate_the_gpiob_clock():
    """F02 不能靠关 GPIOB 时钟造：I2C 初始化会为了 PB6/PB7 再打开它。"""
    main_c = (FIRMWARE / "Src" / "main.c").read_text(encoding="utf-8")
    faults_h = (FIRMWARE / "Inc" / "faults.h").read_text(encoding="utf-8")
    assert "FAULT_LED_CLOCK_OFF" not in main_c
    assert "FAULT_LED_CLOCK_OFF" not in faults_h
    assert "#if !FAULT_LED_NO_INIT" in main_c
    # PB1 只跳过一个 HAL_GPIO_Init，ODR 照写（日志里 led=1，灯却不亮）
    assert "HAL_GPIO_WritePin(GPIOB, GPIO_PIN_1" in main_c


def test_f08_assert_prints_instead_of_spinning_silently():
    """F08 不改 configASSERT 就只有静默死循环，串口一行都不出。"""
    faults_c = (FIRMWARE / "Src" / "faults.c").read_text(encoding="utf-8")
    assert "void fault_assert(" in faults_c
    assert "[fatal] assert failed at" in faults_c
    assert (FIRMWARE / "Inc" / "freertos_assert.h").exists()
    readme = (FIRMWARE / "README.md").read_text(encoding="utf-8")
    assert "configASSERT" in readme and "freertos_assert.h" in readme


def test_f05_prints_the_same_way_as_a_healthy_board():
    """F05 的线索是“一次按键打多行”，不是换一个打印格式。"""
    text = (FIRMWARE / "Src" / "main.c").read_text(encoding="utf-8")
    assert text.count('"[dbg] key=%d\\r\\n"') == 2
    assert "key pressed" not in text
