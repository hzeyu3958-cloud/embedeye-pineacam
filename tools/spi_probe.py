"""单路 UART 探针的独立工具：模拟、真机采集、校准、原始块复算。

用法（仓库根目录；前两条不需要板子和模型密钥）：

    python tools/spi_probe.py --help
    python tools/spi_probe.py simulate --baud 9600 --receiver-baud 115200 --out .probe-demo-9600
    python tools/spi_probe.py capture --external --out bench/raw-1ms --bench
    python tools/spi_probe.py calibrate --freq 1000000 --reference-hz 999987 --time-order-verified
    python tools/spi_probe.py analyze bench/raw-1ms

真机入口必须显式说明接线（--loopback 或 --external），不会自动在两种接线之间切换：
  --loopback  B18(MOSI) 经 1 kΩ 接 B19(MISO)，目标板必须断开；测完断电拆掉这根线。
  --external  B19 接目标板 PA9（经 1 kΩ，共地，只用 3.3 V）。B18/B20/B21 是相机自己输出的脚。

板端需要复制哪些文件：`apps/embedeye/embedeye/probe.py`、`probe_hw.py` 到
`/maixapp/apps/embedeye/embedeye/`（`python tools/board.py deploy embedeye` 会一起拷）。
已部署的包就在 `/maixapp/apps/embedeye/`，应用内 tools 路径不部署，命令行只在电脑上用。
SPI2 对应 B18 MOSI / B19 MISO / B20 SCK / B21 CS1，主机、模式 0、8 位。
"""
import argparse
import importlib.util
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# 板端：脚本可以只拷这一个文件过去，包从已部署的 /maixapp/apps/embedeye 找
for path in (os.path.join(ROOT, "apps", "embedeye"), os.path.join(ROOT, "shared"),
             "/maixapp/apps/embedeye", HERE):
    if path not in sys.path:
        sys.path.insert(0, path)

from embedeye import probe, probe_hw, records        # noqa: E402

_synth = None


def synth_module():
    """样本生成器按需加载：真机只采集/校准时不需要它，板上也就不必拷第二个文件。"""
    global _synth
    if _synth is None:
        path = os.path.join(HERE, "probe_synth.py")
        spec = importlib.util.spec_from_file_location("probe_synth", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _synth = module
    return _synth


def _percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[index]


def timing_stats(blocks, calibration):
    """台架统计：调用耗时、块间等待、实收长度、失败次数、吞吐。

    注意吞吐（8N / 调用耗时）不是线速：它包含驱动和调度开销，不能当 SCK 频率用。
    实际 SCK 只认独立仪器量到的值（--reference-hz）。
    """
    rate = probe.sample_rate_of(calibration)
    calls, gaps, expected, got, failed = [], [], 0, 0, 0
    for position, block in enumerate(blocks or []):
        begin, end = block.get("started_ns"), block.get("ended_ns")
        if begin is not None and end is not None and end >= begin:
            calls.append((end - begin) / 1e6)
        if position and begin is not None:
            previous = blocks[position - 1].get("ended_ns")
            if previous is not None and begin >= previous:
                gaps.append((begin - previous) / 1e6)
        expected += int(block.get("expected_len") or 0)
        got += int(block.get("got_len") or 0)
        if block.get("error"):
            failed += 1
    median_call = _percentile(calls, 0.5)
    throughput = None
    if median_call and expected:
        per_block_bits = 8.0 * float(expected) / max(1, len(blocks or ()))
        throughput = per_block_bits / (median_call / 1000.0)
    return {"blocks": len(blocks or ()), "calls_ms": [round(v, 3) for v in calls],
            "call_p50_ms": round(median_call, 3) if median_call is not None else None,
            "call_p99_ms": round(_percentile(calls, 0.99), 3) if calls else None,
            "call_max_ms": round(max(calls), 3) if calls else None,
            "gap_p50_ms": round(_percentile(gaps, 0.5), 3) if gaps else None,
            "gap_p99_ms": round(_percentile(gaps, 0.99), 3) if gaps else None,
            "gap_max_ms": round(max(gaps), 3) if gaps else None,
            "expected_bytes": expected, "got_bytes": got, "failed": failed,
            "throughput_hz": round(throughput, 1) if throughput else None,
            "requested_hz": (calibration or {}).get("requested_hz"),
            "measured_hz": (calibration or {}).get("measured_hz"),
            "sample_rate_hz": rate or None}


def _prepare_out(path, parser):
    if os.path.isdir(path) and os.listdir(path):
        parser.error("记录目录已存在且非空，拒绝覆盖：%s" % path)
    os.makedirs(path, exist_ok=True)
    return path


def _print_summary(summary, out=print):
    for line in summary.get("lines") or []:
        out(line)
    if summary.get("advice"):
        out(summary["advice"])


# ---------------------------------------------------------------- simulate
def cmd_simulate(args, out=print):
    synth = synth_module()
    blocks = synth.make_blocks(baud=float(args.baud), fs=float(args.fs),
                               block_bytes=int(args.block_bytes), blocks=int(args.blocks),
                               seed=int(args.seed))
    calibration = synth.calibration(fs=float(args.fs), block_bytes=int(args.block_bytes))
    capture = {"status": "ok", "reason": "", "block_bytes": int(args.block_bytes),
               "blocks": blocks, "transfers": len(blocks), "elapsed_s": 0.0}
    measurement = probe.measure_uart(blocks, calibration)
    receiver = {"ok": True, "baud": int(args.receiver_baud), "switched": False}
    summary = probe.summarize_probe(measurement, receiver)
    directory = _prepare_out(args.out, args._parser)
    saved = records.save_probe(directory, capture, measurement, calibration=calibration,
                               summary=summary, question="测一下串口波特率",
                               request_id="sim-%d" % int(float(args.baud)))
    out("模拟（合成样本，不是实测，不能当硬件校准）")
    _print_summary(summary, out)
    out("算法 %s，来源 %s" % (measurement.get("algorithm"), measurement.get("source")))
    if not saved.get("ok"):
        out("记录保存失败：%s" % saved.get("error", ""))
        return 1
    out("记录目录：%s（回放：python tools/replay.py %s --offline --probe）"
        % (directory, directory))
    return 0


# ---------------------------------------------------------------- capture
def _device(args):
    return probe_hw.RealSpi(freq=int(args.freq), block_bytes=int(args.block_bytes),
                            allow_unsafe=bool(getattr(args, "allow_unsafe", False)))


def _capture(args, calibration):
    session = probe_hw.CaptureSession(_device(args), block_bytes=int(args.block_bytes),
                                      max_blocks=int(args.blocks), budget_s=float(args.budget_s))
    return session.run()


def cmd_capture(args, out=print):
    if not (args.loopback or args.external):
        args._parser.error("真机采集必须说明接线：--loopback 或 --external")
    if args.loopback and args.external:
        args._parser.error("--loopback 和 --external 只能选一个（接线不同，不能自动切换）")
    calibration = None
    if args.calibration:
        try:
            calibration = probe_hw.verify_calibration(
                probe_hw.load_calibration(args.calibration), require_hardware=True)
        except probe_hw.ProbeError as exc:
            args._parser.error("校准不可用（%s）：%s" % (exc.reason, exc.message))
    elif not args.bench:
        args._parser.error("没有 --calibration 时只能做台架原始块采集，请显式加 --bench")
    capture = _capture(args, calibration)
    out("接线：%s" % ("回环 B18→B19" if args.loopback else "外部输入 B19←目标板 PA9"))
    measurement = (probe.measure_uart(capture.get("blocks") or [], calibration)
                   if calibration else
                   {"schema": probe.SCHEMA, "algorithm": probe.ALGORITHM, "source": "",
                    "kind": "uart", "status": "not_checked",
                    "reason": "calibration_missing",
                    "message": probe.reason_text("calibration_missing"),
                    "used_blocks": [], "values": {},
                    "quality": {"valid_frames": 0, "bad_frames": 0}})
    summary = probe.summarize_probe(measurement, {"ok": False, "baud": 0, "switched": False})
    directory = _prepare_out(args.out, args._parser)
    saved = records.save_probe(directory, capture, measurement, calibration=calibration or {},
                               summary=summary, question="台架采集",
                               request_id="bench-%d" % int(args.freq))
    stats = timing_stats(capture.get("blocks") or [], calibration or {})
    out("采集：%s%s，%d 块，用时 %.3fs，传输错误 %d"
        % (capture["status"], ("/" + capture["reason"]) if capture.get("reason") else "",
           len(capture.get("blocks") or []), capture.get("elapsed_s", 0.0),
           capture.get("errors", 0)))
    out("调用耗时 P50/P99/最大：%s / %s / %s ms" % (stats["call_p50_ms"], stats["call_p99_ms"],
                                                stats["call_max_ms"]))
    out("块间等待 P50/P99/最大：%s / %s / %s ms（含 Python 开销，不是线上停顿）"
        % (stats["gap_p50_ms"], stats["gap_p99_ms"], stats["gap_max_ms"]))
    out("实收/期望字节：%d / %d；吞吐（8N/调用耗时）：%s Hz（不是 SCK 频率）"
        % (stats["got_bytes"], stats["expected_bytes"], stats["throughput_hz"]))
    if calibration:
        out("测量：%s %s" % (measurement["status"], measurement.get("values") or ""))
    else:
        out("未校准：只导出原始块，不解码（加 --calibration 才能测速率）")
    if not saved.get("ok"):
        out("记录保存失败：%s" % saved.get("error", ""))
        return 1
    out("原始块目录：%s" % directory)
    return 0 if capture["status"] in ("ok", "timeout", "cancelled") else 1


# ---------------------------------------------------------------- calibrate
MAX_CLOCK_SKEW = 0.25   # 折算采样率与请求时钟的最大相对偏差；差太多说明 B19 上不是那个已知方波


def cmd_calibrate(args, out=print):
    """量一次采样率，写校准文件。没有独立仪器就不签正式校准。"""
    if not (args.loopback or args.external):
        args._parser.error("校准必须说明接线：--loopback 或 --external")
    capture = _capture(args, None)
    blocks = capture.get("blocks") or []
    if capture["status"] not in ("ok", "timeout"):
        out("采集失败：%s %s" % (capture["status"], capture.get("reason", "")))
        return 1
    stats = timing_stats(blocks, {"requested_hz": args.freq})
    out("采集 %d 块，用时 %.3fs，调用耗时 P50/P99/最大 %s/%s/%s ms"
        % (len(blocks), capture.get("elapsed_s", 0.0), stats["call_p50_ms"],
           stats["call_p99_ms"], stats["call_max_ms"]))
    out("块间等待 P50/P99/最大 %s/%s/%s ms；实收 %d/%d 字节；失败 %d 块"
        % (stats["gap_p50_ms"], stats["gap_p99_ms"], stats["gap_max_ms"],
           stats["got_bytes"], stats["expected_bytes"], stats["failed"]))
    out("请求时钟 %d Hz；吞吐（8N/调用耗时）%s Hz —— 吞吐不是 SCK" % (args.freq,
                                                              stats["throughput_hz"]))

    measured = float(args.reference_hz or 0)
    evidence = []
    report = {}                       # 存档时写进 measurement.json 的方波核验结果
    source = "hardware"
    note = "独立仪器实测 SCK"
    if args.square_hz:
        # 已知方波：周期(采样点数) × 已知频率 = 实测采样率。必须逐周期等长才可信。
        preview = probe_hw.calibration_template(
            measured or args.freq, requested_hz=args.freq, block_bytes=args.block_bytes,
            source="hardware", evidence="square")
        square = probe.measure_square(blocks, preview)
        if square["status"] != "ok":
            out("已知方波核验失败：%s" % square["message"])
            return 1
        report = square
        derived = square["period_samples"] * float(args.square_hz)
        deviation = 100.0 * (derived / float(args.freq) - 1.0) if args.freq else -100.0
        out("已知方波：标称 %d Hz，量到 %.3f 点/周期（占空比 %.1f%%，%d 个周期）"
            "→ 折算采样率 %.0f Hz（请求 %d Hz，偏差 %+.1f%%）"
            % (args.square_hz, square["period_samples"], square["duty"] * 100,
               square["periods"], derived, args.freq, deviation))
        out("逐周期等长：最大极差 %.2f%%（阈值 %.1f%%）"
            % (square["max_spread"] * 100, probe.MAX_SQUARE_SPREAD * 100))
        if abs(deviation) > MAX_CLOCK_SKEW * 100:
            # 「逐周期等长」只说明它是个稳定的周期信号：串口连续发 0x55 也能过这一关。
            # SPI 主机的实际时钟不会离请求值太远，差这么多就是接错脚，或者 --square-hz 填错了。
            out("折算采样率和请求时钟差了 %.0f%%（上限 %.0f%%）：B19 上多半不是那个已知方波，"
                "不写校准文件。查接线，核对 --square-hz"
                % (abs(deviation), MAX_CLOCK_SKEW * 100))
            return 1
        evidence.append("square-%dHz" % args.square_hz)
        if args.square_calibration:
            if not args.time_order_verified:
                out("方波要做正式校准，必须同时给 --time-order-verified（外部非对称序列核对过）")
                return 1
            source = "known_square"
            note = "F103 晶振驱动已知方波：%d 个周期逐周期等长，极差 %.2f%%" % (
                square["periods"], square["max_spread"] * 100)
        else:
            note = "已知方波初筛，连续性未验证（不能签正式校准）"
        if not measured:
            measured = derived
    if not measured:
        out("没有独立时基：不给正式校准。补 --reference-hz（仪器实测 SCK）"
            "或 --square-hz --square-calibration（F103 晶振方波）后重跑。")
        return 1
    calibration = probe_hw.calibration_template(
        measured, requested_hz=args.freq, block_bytes=args.block_bytes,
        source=source, board=args.board, software=args.software,
        evidence=",".join(evidence + ([args.calibration] if args.calibration else [])),
        note=note, calibration_id=args.id)
    signed = bool((args.reference_hz or args.square_calibration) and args.time_order_verified)
    calibration["verified"] = signed
    calibration["time_order_verified"] = bool(args.time_order_verified)
    path = os.path.join(args.out, "calibration.json") if args.out else args.calibration
    if not path:
        path = os.path.join(ROOT, "data", "calibration", "spi2-%dk.json" % round(measured / 1000.0))
    probe_hw.save_calibration(path, calibration)
    if args.out:
        # 证据和校准文件放在一起：原始块 + 校准快照，以后能复算「这个采样率是怎么来的」
        saved = records.save_probe(args.out, capture, report, calibration=calibration,
                                   question="采样率校准",
                                   request_id="calibration-%d" % int(args.freq or 0))
        if not saved.get("ok"):
            out("原始块没存下来（%s）：校准文件已写，但这次校准没有留下证据"
                % saved.get("error", ""))
    out("实测采样率 %.1f Hz（请求 %d Hz，偏差 %+.3f%%)"
        % (measured, args.freq, 100.0 * (measured - args.freq) / args.freq))
    out("校准文件：%s（verified=%s，time_order_verified=%s）"
        % (path, calibration["verified"], calibration["time_order_verified"]))
    if not calibration["verified"]:
        out("未签正式校准：应用侧只接受 verified 且时间顺序已核对的校准文件")
    return 0


# ---------------------------------------------------------------- bench
DEFAULT_LENGTHS = "48,50,51,52,54,256,512,1024,2048,4096,8192"
DEFAULT_FREQS = "250000,500000,1000000,2000000"


def _int_list(text, default):
    raw = text or default
    out = []
    for part in str(raw).replace(" ", "").split(","):
        if part:
            out.append(int(part))
    return out


def _first_diff(left, right):
    for index, (a, b) in enumerate(zip(left, right)):
        if a != b:
            return index
    return -1 if len(left) == len(right) else min(len(left), len(right))


def _run_one(freq, length, repeat, loopback):
    """跑一档：独立开一次 SPI、重复 N 次、核对长度（回环时核对内容）。"""
    row = {"freq": freq, "length": length, "ok": False}
    device = probe_hw.RealSpi(freq=freq, block_bytes=length)
    calls, echo_ok, echo_bad, first = [], 0, 0, -1
    try:
        device.open()
        expected = bytes(length)
        for _ in range(int(repeat)):
            begin = probe_hw.now_ns()
            raw = bytes(device.write_read(expected, length) or b"")
            calls.append((probe_hw.now_ns() - begin) / 1e6)
            if len(raw) != length:
                row["error"] = "length %d/%d" % (len(raw), length)
                return row
            if loopback:
                if raw == expected:
                    echo_ok += 1
                else:
                    echo_bad += 1
                    if first < 0:
                        first = _first_diff(raw, expected)
        row.update(ok=True, repeat=int(repeat), echo_ok=echo_ok, echo_bad=echo_bad,
                   first_diff=first, call_p50_ms=round(_percentile(calls, 0.5), 3),
                   call_max_ms=round(max(calls), 3) if calls else None)
    except Exception as exc:
        row["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:70])
    finally:
        device.close()
    return row


def _row_line(row, loopback, repeat):
    if not row.get("ok"):
        return "%7d Hz  %5d B  FAIL  %s" % (row["freq"], row["length"], row.get("error"))
    detail = ("回声一致 %d/%d" % (row["echo_ok"], repeat) if loopback
              else "长度一致 %d/%d" % (repeat, repeat))
    line = "%7d Hz  %5d B  OK    %s  调用 P50 %.3f ms" % (
        row["freq"], row["length"], detail, row.get("call_p50_ms") or 0.0)
    if row.get("first_diff", -1) >= 0:
        line += "\n                         内容差异首字节位置 %d" % row["first_diff"]
    return line


def cmd_bench(args, out=print):
    """台架长度/时钟扫描（规格 G1/G2 的软件侧）：等长、可重复、内容一致。

    **每档都单独进程跑一次**：这块板子上同一个进程里换块长会把内核打挂
    （48→50→51→52 复现过；同尺寸重复、只换一次、每档新开设备都试过，仍会崩），
    所以一次给多档时本工具用子进程逐档执行，一档崩掉只影响那一档。

    回环时发送什么就该收回什么，内容不一致会打印第一个不同的字节位置；
    外部输入只能核对长度，内容由被测板决定。真实 SCK 仍要独立仪器或已知方波确认。
    """
    if not (args.loopback or args.external):
        args._parser.error("bench 必须说明接线：--loopback 或 --external")
    if args.allow_unsafe:
        out("警告：已跳过块长安全检查，崩溃会让板子重启；只用于台架排障")
    lengths = _int_list(args.lengths, DEFAULT_LENGTHS)
    freqs = _int_list(args.freqs, DEFAULT_FREQS)
    pairs = [(freq, length) for freq in freqs for length in lengths]
    rows = []
    try:
        if args._one:
            row = _run_one(pairs[0][0], pairs[0][1], args.repeat, args.loopback)
            print("ROW " + json.dumps(row, ensure_ascii=False), flush=True)
            return 0 if row["ok"] else 1
        for freq, length in pairs:
            if len(pairs) == 1:
                row = _run_one(freq, length, args.repeat, args.loopback)
            else:
                row = _bench_in_child(args, freq, length, out)
            rows.append(row)
            out(_row_line(row, args.loopback, int(args.repeat)))
            sys.stdout.flush()
    finally:
        summary = {"created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "mode": "loopback" if args.loopback else "external",
                   "requested_freqs": freqs, "lengths": lengths, "repeat": int(args.repeat),
                   "note": "每档独立进程；同进程换块长会崩板",
                   "rows": rows}
        if args.out:
            os.makedirs(args.out, exist_ok=True)
            with open(os.path.join(args.out, "bench.json"), "w", encoding="utf-8",
                      newline="\n") as handle:
                json.dump(summary, handle, ensure_ascii=False, indent=2)
            out("明细：%s" % os.path.join(args.out, "bench.json"))
    failed = [row for row in rows if not row.get("ok")]
    if failed:
        out("失败 %d 档；先按上面第一处 FAIL 排查（长度/接线/频率）" % len(failed))
        return 1
    out("全部通过：这只能说明长度与顺序稳定，采样率仍要独立仪器或已知方波确认")
    return 0


def _bench_in_child(args, freq, length, out=print):
    """一档一个子进程：崩了只丢这一档。"""
    import subprocess
    command = [sys.executable, os.path.abspath(__file__), "bench",
               "--loopback" if args.loopback else "--external",
               "--freqs", str(freq), "--lengths", str(length),
               "--repeat", str(args.repeat), "--_one"]
    proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    text = proc.stdout.decode("utf-8", "replace")
    for line in text.splitlines():
        if line.startswith("ROW "):
            try:
                return json.loads(line[4:])
            except ValueError:
                break
    reason = "子进程退出码 %s" % proc.returncode
    if proc.returncode in (-11, 139):
        reason = "进程崩溃（内核/驱动问题，这块长度不可用）"
    return {"freq": freq, "length": length, "ok": False, "error": reason}


# ---------------------------------------------------------------- analyze
def cmd_analyze(args, out=print):
    """用原始块复算，不碰硬件、不读本机配置。"""
    directory = args.dir
    probe_dir = directory if os.path.basename(os.path.normpath(directory)) == "probe" \
        else os.path.join(directory, "probe")
    if not os.path.isdir(probe_dir):
        args._parser.error("找不到 probe 目录：%s" % probe_dir)
    record = records.load_probe(os.path.dirname(os.path.normpath(probe_dir)))
    if record is None:
        args._parser.error("probe/meta.json 缺失或损坏：%s" % probe_dir)
    calibration = record["calibration"]
    if args.calibration:
        calibration = probe_hw.load_calibration(args.calibration)
    measurement = probe.measure_uart(record["blocks"], calibration)
    out("记录：%s（来源 %s，请求 %s）" % (probe_dir, record.get("source", ""),
                                    record.get("request", "")))
    out("状态：%s %s" % (measurement["status"], measurement.get("reason", "")))
    if measurement.get("values"):
        out("实测：%.1f Bd（位宽 %.3f µs），有效帧 %d"
            % (measurement["values"]["baud_bd"], measurement["values"]["bit_us"],
               measurement["quality"].get("valid_frames", 0)))
    else:
        out("未检查：%s" % measurement.get("message", ""))
    return 0 if measurement["status"] == "ok" else 1


# ---------------------------------------------------------------- CLI
def build_parser():
    parser = argparse.ArgumentParser(
        prog="spi_probe.py",
        description="EmbedEye 单路 UART 探针：模拟、真机采集、校准、复算（默认不碰硬件）")
    sub = parser.add_subparsers(dest="command")

    sim = sub.add_parser("simulate", help="用合成样本跑一遍生成→采集→测量→保存（不碰硬件）")
    sim.add_argument("--baud", type=float, default=9600, help="发送端速率（生成用，默认 9600）")
    sim.add_argument("--receiver-baud", type=int, default=115200, help="接收端配置（默认 115200）")
    sim.add_argument("--fs", type=float, default=1e6, help="校准采样率 Hz（默认 1e6）")
    sim.add_argument("--block-bytes", type=int, default=probe_hw.BLOCK_BYTES)
    sim.add_argument("--blocks", type=int, default=3)
    sim.add_argument("--seed", type=int, default=7, help="固定种子，样本可复现")
    sim.add_argument("--out", required=True, help="记录目录（必须不存在或为空）")
    sim.set_defaults(func=cmd_simulate)

    cap = sub.add_parser("capture", help="真机按块采原始数据（必须说明回环还是外部输入）")
    cap.add_argument("--loopback", action="store_true", help="B18 经 1k 接 B19（目标板断开）")
    cap.add_argument("--external", action="store_true", help="B19 接目标板 PA9（经 1k，共地）")
    cap.add_argument("--freq", type=int, default=probe_hw.SPI_FREQ_HZ, help="请求 SCK Hz")
    cap.add_argument("--block-bytes", type=int, default=probe_hw.BLOCK_BYTES)
    cap.add_argument("--blocks", type=int, default=probe_hw.MAX_BLOCKS)
    cap.add_argument("--budget-s", type=float, default=probe_hw.BUDGET_S)
    cap.add_argument("--calibration", default="", help="校准文件；没有就只能台架采原始块")
    cap.add_argument("--bench", action="store_true", help="台架：无校准也允许采原始块")
    cap.add_argument("--allow-unsafe", action="store_true",
                    help="跳过块长安全检查（51/54/8192 会让板子崩溃重启，仅台架排障用）")
    cap.add_argument("--out", required=True, help="原始块目录（必须不存在或为空）")
    cap.set_defaults(func=cmd_capture)

    cal = sub.add_parser("calibrate", help="量采样率并写校准文件（需要独立时基或已知方波）")
    cal.add_argument("--loopback", action="store_true")
    cal.add_argument("--external", action="store_true")
    cal.add_argument("--freq", type=int, default=probe_hw.SPI_FREQ_HZ, help="请求 SCK Hz")
    cal.add_argument("--block-bytes", type=int, default=probe_hw.BLOCK_BYTES)
    cal.add_argument("--blocks", type=int, default=30, help="台架建议 30 块")
    cal.add_argument("--budget-s", type=float, default=60.0)
    cal.add_argument("--reference-hz", type=int, default=0, help="仪器独立测到的 SCK Hz")
    cal.add_argument("--square-hz", type=int, default=0, help="独立已知方波频率 Hz（F103 晶振输出）")
    cal.add_argument("--square-calibration", action="store_true",
                     help="把逐周期等长的晶振方波当正式校准（还需 --time-order-verified）")
    cal.add_argument("--time-order-verified", action="store_true",
                     help="已用外部非对称序列核对过时间顺序")
    cal.add_argument("--allow-unsafe", action="store_true",
                     help="跳过块长安全检查（51/54/8192 会让板子崩溃重启，仅台架排障用）")
    cal.add_argument("--board", default="", help="板卡名（写进校准，用于核对）")
    cal.add_argument("--software", default="", help="镜像/MaixPy 版本（写进校准）")
    cal.add_argument("--id", default="", help="校准编号")
    cal.add_argument("--out", default="", help="原始块与 calibration.json 输出目录")
    cal.add_argument("--calibration", default="", help="校准文件路径（不写 --out 时用）")
    cal.set_defaults(func=cmd_calibrate)

    ben = sub.add_parser("bench", help="长度/时钟扫描：等长、可重复、回环时内容一致")
    ben.add_argument("--loopback", action="store_true", help="B18 经 1k 接 B19（目标板断开）")
    ben.add_argument("--external", action="store_true", help="B19 接外部信号（只能核对长度）")
    ben.add_argument("--freqs", default=DEFAULT_FREQS,
                     help="时钟列表，Hz 逗号分隔（默认 250000,500000,1000000,2000000）")
    ben.add_argument("--lengths", default=DEFAULT_LENGTHS, help="块长列表，字节")
    ben.add_argument("--repeat", type=int, default=10, help="每档重复次数（默认 10）")
    ben.add_argument("--out", default="", help="bench.json 输出目录（可选）")
    ben.add_argument("--allow-unsafe", action="store_true",
                    help="跳过块长安全检查（51/54/8192 会让板子崩溃重启，仅台架排障用）")
    ben.add_argument("--_one", action="store_true", help=argparse.SUPPRESS)
    ben.set_defaults(func=cmd_bench)

    ana = sub.add_parser("analyze", help="用已保存的原始块复算（不碰硬件）")
    ana.add_argument("dir", help="记录目录或其中的 probe 目录")
    ana.add_argument("--calibration", default="", help="换成另一份校准（默认用记录里的）")
    ana.set_defaults(func=cmd_analyze)
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if not argv:
        parser.print_help()
        return 0
    args = parser.parse_args(argv)
    args._parser = parser
    if not hasattr(args, "func"):
        parser.print_help()
        return 0
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
