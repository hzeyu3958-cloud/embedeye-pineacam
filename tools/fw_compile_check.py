"""用 arm-none-eabi-gcc 真编一遍故障固件（每个 FAULT_ID），并核对 -Os 下 F07 的栈数组还在。

为什么要有这个脚本：仓库里没有 STM32F1 的 HAL 包，也没法在这里烧录，所以 CI 只能覆盖
Python 部分。但“能不能编过”“-Os 会不会把那个数组优化掉”这两件事编译器能回答，不该靠
肉眼看代码。`firmware/stub/` 里是只用得上的假 HAL/FreeRTOS 头，类型对得上、不运行。

    python tools/fw_compile_check.py                 # 编译 0..11 每个 FAULT_ID
    python tools/fw_compile_check.py --ids 0 7 --keep # 只编两个，保留 .o/.s

退出码 0 = 全部编过且 F07 的数组没被优化掉；非 0 = 有失败项。
找不到 arm-none-eabi-gcc 时退出码 2（测试里会跳过）。
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware"
STUB = FIRMWARE / "stub"
SOURCES = ("Src/main.c", "Src/faults.c", "Src/oled_ssd1306.c")
ALL_IDS = tuple(range(0, 12))
NO_TOOLCHAIN = 2


def find_gcc(explicit=""):
    """按 显式参数 → 环境变量 → PATH → Windows 默认安装位置 找编译器。"""
    if explicit:
        return explicit
    env = os.environ.get("ARM_NONE_EABI_GCC", "")
    if env:
        return env
    for name in ("arm-none-eabi-gcc.exe", "arm-none-eabi-gcc"):
        found = shutil.which(name)
        if found:
            return found
    for pattern in ("C:/Program Files (x86)/Arm GNU Toolchain arm-none-eabi/*/bin/arm-none-eabi-gcc.exe",
                    "C:/Program Files/Arm GNU Toolchain arm-none-eabi/*/bin/arm-none-eabi-gcc.exe"):
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]
    return ""


def base_flags():
    return [
        "-mcpu=cortex-m3", "-mthumb", "-std=gnu11", "-Os",
        "-Wall", "-Wextra",
        # 新版 GCC 把隐式声明当错误，缺 MX_*_Init 原型这类问题要在这一步暴露。
        # 其余警告也一律当错误：这个固件不大，带着警告上真机排查很贵。
        "-Werror",
        "-ffunction-sections", "-fdata-sections",
        "-I", str(STUB), "-I", str(FIRMWARE / "Inc"),
    ]


def run(cmd, cwd):
    proc = subprocess.run(cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace")
    return proc.returncode, proc.stdout


def build(gcc, fault_id, outdir, asm=False, source="Src/main.c"):
    """编一个源文件；asm=True 时只出汇编（用来核对优化结果）。"""
    stem = Path(source).stem
    suffix = ".s" if asm else ".o"
    out = Path(outdir) / ("%s_f%d%s" % (stem, fault_id, suffix))
    cmd = [gcc] + base_flags() + ["-DFAULT_ID=%d" % fault_id,
                                  "-S" if asm else "-c",
                                  str(FIRMWARE / source), "-o", str(out)]
    code, text = run(cmd, ROOT)
    return code, text, out


def compile_all(gcc, fault_id, outdir):
    """三个源文件都编一遍，返回 (失败列表, 警告文本)。"""
    failures = []
    warnings = []
    for source in SOURCES:
        code, text, _ = build(gcc, fault_id, outdir, source=source)
        if text.strip():
            warnings.append("%s: %s" % (source, text.strip()))
        if code != 0:
            failures.append("%s（FAULT_ID=%d）编译失败：\n%s" % (source, fault_id, text.strip()))
    return failures, warnings


def function_body(text, name):
    """从汇编里抠出一个函数的指令行（不含 .L 本地标签块之外的杂项）。"""
    lines = text.splitlines()
    body = []
    inside = False
    for line in lines:
        if line.startswith(name + ":"):
            inside = True
            continue
        if inside:
            if line.startswith("\t.size") or line.startswith("\t.section"):
                break
            body.append(line)
    return body


def stack_bytes(body):
    """函数里给局部数组腾了多少字节栈（看 sub sp, sp, #N）。"""
    best = 0
    for line in body:
        if "sub" in line and "sp, sp, #" in line:
            try:
                value = int(line.split("#", 1)[1].split()[0].split(",")[0], 0)
            except (IndexError, ValueError):
                continue
            best = max(best, value)
    return best


def store_count(body):
    """往栈上写数据的指令数（str/strb/strh）。"""
    total = 0
    for line in body:
        head = line.strip().split()[0] if line.strip() else ""
        if head in ("str", "strb", "strh", "stmia", "stmdb", "push"):
            total += 1
    return total


def check_overflow_array(gcc, outdir):
    """F07：-Os 下 overflow_task 必须真的在栈上写 64 字节。"""
    code, text, path = build(gcc, 7, outdir, asm=True)
    if code != 0:
        return ["FAULT_ID=7 出汇编失败：\n%s" % text.strip()]
    asm = path.read_text(encoding="utf-8", errors="replace")
    body = function_body(asm, "overflow_task")
    if not body:
        return ["汇编里找不到 overflow_task：%s" % path]
    used = stack_bytes(body)
    stores = store_count(body)
    problems = []
    if used < 64:
        problems.append("overflow_task 只给局部数组留了 %d 字节栈（应该 ≥ 64），"
                        "数组可能被优化掉了" % used)
    if stores < 1:
        problems.append("overflow_task 里没有任何写栈指令，64 字节的填充循环被删掉了")
    return problems


def knock_out_volatile(gcc, outdir):
    """反证：把 volatile 去掉之后，同样检查必须失败——不然上面的检查就是空的。"""
    source = (FIRMWARE / "Src/main.c").read_text(encoding="utf-8")
    if "volatile char big[64];" not in source:
        return ["main.c 里找不到 'volatile char big[64];'，F07 的注入可能又被改回去了"]
    plain = source.replace("volatile char big[64];", "char big[64];")
    tmp = Path(outdir) / "main_novolatile.c"
    tmp.write_text(plain, encoding="utf-8")
    out = Path(outdir) / "main_novolatile.s"
    cmd = [gcc] + base_flags() + ["-DFAULT_ID=7", "-S", str(tmp), "-o", str(out)]
    code, text = run(cmd, ROOT)
    if code != 0:
        return ["去掉 volatile 的对照编译失败（说明检查环境本身有问题）：\n%s" % text.strip()]
    body = function_body(out.read_text(encoding="utf-8", errors="replace"), "overflow_task")
    if stack_bytes(body) >= 64 and store_count(body) >= 1:
        return ["去掉 volatile 之后数组仍然占满 64 字节栈，"
                "说明这个检查抓不到优化问题，需要复核"]
    return []


def main(argv=None):
    ap = argparse.ArgumentParser(description="编一遍故障固件，核对每个 FAULT_ID 和 F07 的栈数组")
    ap.add_argument("--ids", type=int, nargs="*", default=list(ALL_IDS), help="要编的 FAULT_ID")
    ap.add_argument("--gcc", default="", help="arm-none-eabi-gcc 路径（默认自动找）")
    ap.add_argument("--keep", action="store_true", help="保留 .o/.s，方便自己看")
    args = ap.parse_args(argv)

    gcc = find_gcc(args.gcc)
    if not gcc:
        print("找不到 arm-none-eabi-gcc：装 Arm GNU Toolchain 或用 --gcc 指定路径", file=sys.stderr)
        return NO_TOOLCHAIN

    outdir = tempfile.mkdtemp(prefix="fwcheck_")
    problems = []
    warning_lines = []
    try:
        for fault_id in args.ids:
            fails, warns = compile_all(gcc, fault_id, outdir)
            problems += fails
            warning_lines += warns
            print("FAULT_ID=%-2d %s" % (fault_id, "编过" if not fails else "失败"))

        if 7 in args.ids:
            problems += check_overflow_array(gcc, outdir)
            problems += knock_out_volatile(gcc, outdir)

        for line in warning_lines:
            print("警告/输出：%s" % line, file=sys.stderr)
        if problems:
            print("", file=sys.stderr)
            for item in problems:
                print("问题：%s" % item, file=sys.stderr)
            return 1
        print("全部编过，F07 的 64 字节栈数组在 -Os 下还在")
        return 0
    finally:
        if args.keep:
            print("产物留在 %s" % outdir)
        else:
            shutil.rmtree(outdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
