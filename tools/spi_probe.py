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
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for path in (os.path.join(ROOT, "apps", "embedeye"), os.path.join(ROOT, "shared"), HERE):
    if path not in sys.path:
        sys.path.insert(0, path)

from embedeye import probe, probe_hw, records        # noqa: E402


def _load_synth():
    """样本生成器按文件加载，确保它和 embedeye.probe 不是同一个模块对象。"""
    path = os.path.join(HERE, "probe_synth.py")
    spec = importlib.util.spec_from_file_location("probe_synth", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


synth = _load_synth()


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
    return probe_hw.RealSpi(freq=int(args.freq), block_bytes=int(args.block_bytes))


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
    if args.square_hz:
        # 已知方波初筛：一个周期占多少个采样点 × 已知频率 = 实测采样率
        preview = probe_hw.calibration_template(
            measured or args.freq, requested_hz=args.freq, block_bytes=args.block_bytes,
            source="hardware", evidence="square")
        square = probe.measure_square(blocks, preview)
        if square["status"] != "ok":
            out("已知方波核验失败：%s" % square["message"])
            return 1
        derived = square["period_samples"] * float(args.square_hz)
        out("已知方波：标称 %d Hz，量到 %.3f 点/周期（占空比 %.1f%%，%d 个周期）"
            "→ 折算采样率 %.0f Hz"
            % (args.square_hz, square["period_samples"], square["duty"] * 100,
               square["periods"], derived))
        evidence.append("square-%dHz" % args.square_hz)
        if not measured:
            measured = derived
    if not measured:
        out("没有独立时基：不给正式校准。补 --reference-hz（仪器实测 SCK）"
            "或 --square-hz（已知方波）后重跑。")
        return 1
    calibration = probe_hw.calibration_template(
        measured, requested_hz=args.freq, block_bytes=args.block_bytes,
        source="hardware", board=args.board, software=args.software,
        evidence=",".join(evidence + ([args.calibration] if args.calibration else [])),
        note=("已知方波初筛，连续性未验证" if not args.reference_hz else "独立仪器实测"),
        calibration_id=args.id)
    calibration["verified"] = bool(args.reference_hz) and bool(args.time_order_verified)
    calibration["time_order_verified"] = bool(args.time_order_verified)
    path = os.path.join(args.out, "calibration.json") if args.out else args.calibration
    if not path:
        path = os.path.join(ROOT, "data", "calibration", "spi2-%dk.json" % round(measured / 1000.0))
    probe_hw.save_calibration(path, calibration)
    out("实测采样率 %.1f Hz（请求 %d Hz，偏差 %+.3f%%)"
        % (measured, args.freq, 100.0 * (measured - args.freq) / args.freq))
    out("校准文件：%s（verified=%s，time_order_verified=%s）"
        % (path, calibration["verified"], calibration["time_order_verified"]))
    if not calibration["verified"]:
        out("未签正式校准：应用侧只接受 verified 且时间顺序已核对的校准文件")
    return 0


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
    cal.add_argument("--square-hz", type=int, default=0, help="已知方波频率 Hz（初筛用）")
    cal.add_argument("--time-order-verified", action="store_true",
                     help="已用外部非对称序列核对过时间顺序")
    cal.add_argument("--board", default="", help="板卡名（写进校准，用于核对）")
    cal.add_argument("--software", default="", help="镜像/MaixPy 版本（写进校准）")
    cal.add_argument("--id", default="", help="校准编号")
    cal.add_argument("--out", default="", help="原始块与 calibration.json 输出目录")
    cal.add_argument("--calibration", default="", help="校准文件路径（不写 --out 时用）")
    cal.set_defaults(func=cmd_calibrate)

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
