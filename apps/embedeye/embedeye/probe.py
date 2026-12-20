"""单路数字采样 → UART 发送速率测量（纯函数，只用标准库）。

为什么单独一个模块：这条路径要在三种地方跑同一份代码——板子上的按钮/语音、电脑上的
`tools/spi_probe.py`、以及离线回放。所以这里不 import maix、不读文件、不联网、不看
故障编号/标签/文件名，只吃「原始字节 + 校准」吐出固定结构的 JSON。

约定
  - 每块原始数据是 SPI 采到的样本字节，每字节 8 个采样点；SPI 字节内先收到高位（msb）。
  - UART 数据位是低位先发（lsb），这两件事分开记：`SPI_BIT_ORDER` / `UART_DATA_ORDER`。
  - 采样率只从校准里的「独立实测 Hz」取，绝不用被测 UART 的标称速率反推。
  - 块之间不拼帧、不跨块算边沿间隔：每次请求只汇总帧统计和估值。

测量原理（不做「最短游程＝一位」那种估算）
  1. 先按候选档位估一个位宽，用相邻边沿的间距做整数位拟合，得到连续位宽估值；
  2. 再用拟合出的位宽回到每个下降沿，按位中心验证 8-N-1（起始位低、8 位低位先发、停止位高）；
  3. 只有「拟合速率落在候选档位 ±10% 内、残差小、帧够多、解出来的文本像正常日志」才认。
  所以返回的是连续估值（例如 9598.3 Bd），不是最近的标称档位。

阈值集中在下面的常量里，测试按这些常量取边界。
"""
import re

SCHEMA = 1
ALGORITHM = "uart-v1"

SPI_BIT_ORDER = "msb"          # SPI 字节内的采样顺序
UART_DATA_ORDER = "lsb"        # UART 数据位顺序：低位先发（8-N-1 就是这么定义的）
DEFAULT_CANDIDATES = (9600, 115200)

MIN_SAMPLES_PER_BIT = 8.0      # 每位至少 8 点，否则 8.68 点/位这种会被四舍五入抹掉
MIN_EDGES = 8                  # 至少这么多个边沿才可能拟合位宽
MIN_RUNS_FIT = 6               # 参与拟合的完整游程数
MIN_FRAMES_PER_BLOCK = 3
MIN_BLOCKS = 2
MIN_FRAMES_TOTAL = 10
MAX_BLOCK_SPREAD = 0.02        # 块间估值极差 / 中位数
MAX_RATE_DEVIATION = 0.10      # 拟合速率与候选档位的最大相对偏差（候选只用来搜索）
MAX_FIT_RESIDUAL = 0.15        # 平均拟合残差（位）
MAX_RUN_TOLERANCE = 0.45       # 单个游程与整数位允许的偏差（位），超过就不参与拟合
MAX_BAD_RATIO = 0.30           # 坏帧 / (好帧 + 坏帧)；速率或位序不对时坏帧会大量出现
MIN_CHAIN_RATIO = 0.80         # 相邻有效帧应正好隔 10 位（UART 背靠背发送），接不上就是解错了
CHAIN_TOLERANCE = 0.35         # 相邻帧间隔允许的偏差（位）
MIN_PRINTABLE = 0.95           # 解码文本里可打印字符比例
MIN_SQUARE_PERIODS = 10         # 已知方波至少要 10 个完整周期才算数
MAX_SQUARE_SPREAD = 0.03       # 逐周期等长：极差/中位数不得超过 3%
FRAME_BITS = 10                # 起始位 + 8 数据位 + 停止位

# 证据不足/系统异常时的机器可读原因 + 中文提示。顺序即「挑最有用的一条报给用户」的优先级。
REASON_TEXT = {
    "disabled": "探针未启用（ee_probe_enabled=false）",
    "calibration_missing": "没有校准文件：探针要先做一次校准，未校准不报数",
    "calibration_invalid": "校准文件不完整或数值不合法",
    "calibration_mode": "校准的 SPI 模式不是 0（本探针只支持模式 0）",
    "calibration_bits": "校准的位宽不是 8 位",
    "calibration_mismatch": "这次采到的块长与校准的块长不一致，校准不适用",
    "calibration_synthetic": "这是模拟校准，不能用于真机测量",
    "calibration_unverified": "校准未核验：缺独立时基或参考方波证据，不报数",
    "calibration_time_order": "校准没有核对外部时间顺序，不报数",
    "calibration_board": "校准不是为这块板子做的，不报数",
    "calibration_software": "校准不是为当前软件版本做的：镜像或 MaixPy 升级后要重新校准",
    "no_blocks": "这次没有采到任何数据块",
    "acquisition_failed": "采集出错：读到的块都有传输错误，不能补零",
    "busy": "探针正忙：上一次采集还没结束",
    "cancelled": "已取消，这次不留测量值",
    "timeout": "采集超时（预算 5 秒），这次不留测量值",
    "device_error": "采集设备报错，检查 SPI 是否被占用、接线是否松动",
    "pinmap": "探针引脚复用失败：检查 B18/B19/B20/B21 有没有被别的功能占用",
    "short_read": "读回的字节数少于请求长度（短读），这块不能用",
    "length_mismatch": "读回的字节数与声明不一致，这块不能用",
    "short_block": "块太短，装不下一个完整帧：调大块长或换更低的候选速率",
    "insufficient_sample_rate": "采样率太低：每位不足 8 点，无法分辨位宽",
    "idle": "这一块没有边沿（一直是高或一直是低），说明本窗口没信号",
    "square_not_uniform": "方波每个周期不一样长：这个已知源不能当独立时基",
    "unsafe_block_length": "块长会让板子崩溃重启：拒绝采集，改用 4 的倍数且不超过 4096 字节",
    "no_edges": "这一块没有边沿，看不到数字波形",
    "insufficient_edges": "边沿太少，拟合不出位宽",
    "rate_mismatch": "拟合出的速率不落在 9600/115200 附近：不是本探针支持的速率",
    "bad_stop_bits": "停止位不对（按 8-N-1 校验失败），检查发送端是不是 8 数据位 1 停止位",
    "frame_errors": "帧与帧接不上、坏帧太多：速率或采样位序不对，8-N-1 帧结构对不上",
    "insufficient_frames": "完整有效帧太少，证据不足",
    "blocks_missing": "合格块不足两个：每块至少 3 帧、合计至少 10 帧才报数",
    "block_spread": "两块之间的估值相差超过 2%，不自洽",
    "ambiguous_candidates": "两个候选速率都能解释这段波形，不自洽",
    "repetitive_pattern": "整块只有重复的同一个字节（台架刺激），不能单独当作应用侧有效日志",
    "implausible_text": "解出来的内容不像正常日志文本，可能是误判",
    "unsupported_order": "校准里的采样位序不是 msb/lsb",
    "no_candidate": "没有可用的候选速率，这次不给数值",
    "no_measurement": "没有测量结果",
}

# 原因优先级：多块都失败时，报最能指导用户的那一条
_REASON_PRIORITY = (
    "short_read", "length_mismatch", "calibration_mismatch", "device_error", "busy",
    "cancelled", "timeout", "no_blocks", "acquisition_failed",
    "short_block", "insufficient_sample_rate", "no_edges", "idle", "insufficient_edges",
    "rate_mismatch", "bad_stop_bits", "frame_errors", "insufficient_frames",
    "ambiguous_candidates", "repetitive_pattern", "implausible_text",
    "blocks_missing", "block_spread",
)

# 单个候选失败时，越具体的诊断越先报（比「解不出来」有用得多）
_CANDIDATE_REASON_ORDER = (
    "short_block", "insufficient_sample_rate", "bad_stop_bits", "rate_mismatch",
    "frame_errors", "insufficient_frames", "insufficient_edges",
    "repetitive_pattern", "implausible_text", "ambiguous_candidates",
)

# 语音/文字里明确要求「测波特率」才算探针请求；「串口乱码怎么办」仍旧走原问答。
PROBE_PATTERNS = (
    r"测.{0,6}波特率", r"量.{0,6}波特率", r"波特率.{0,6}(?:测|量|多少|是|对不对|对不)",
    r"(?:测|量|看看|看一下|查).{0,6}串口.{0,4}(?:速率|速度|波特)",
    r"串口.{0,6}(?:发送|收发).{0,4}(?:速率|速度|波特)",
    r"(?:测|量)一?下?(?:串口|uart)", r"\bbaud\b", r"\buart\s*rate\b",
)
_PROBE_RE = re.compile("|".join(PROBE_PATTERNS), re.I)


def is_probe_request(text):
    """这句话是不是明确要求测串口速率。"""
    return bool(_PROBE_RE.search(text or ""))


def reason_text(reason):
    return REASON_TEXT.get(reason or "", reason or "")


def _message(reason, extra=""):
    text = reason_text(reason)
    return (text + "（" + extra + "）") if extra else text


# ---------------------------------------------------------------- 解包
_MSB_TABLE = [bytes(((b >> (7 - i)) & 1) for i in range(8)) for b in range(256)]
_LSB_TABLE = [bytes(((b >> i) & 1) for i in range(8)) for b in range(256)]


def unpack_samples(raw, order=SPI_BIT_ORDER):
    """把打包的采样字节拆成一个字节一个采样点（0/1），返回 bytes。

    用查找表而不是逐位算术：一块 4096 字节是 32768 个点，板子上每一位都建成 Python
    对象会很慢，这里一次性拼好。
    """
    table = {"msb": _MSB_TABLE, "lsb": _LSB_TABLE}.get(order)
    if table is None:
        raise ValueError("unknown sample order: %r" % (order,))
    out = bytearray()
    for value in bytes(raw or b""):
        out += table[value]
    return bytes(out)


def _edges(bits):
    """返回 [(位置, 跳变后的电平)]，忽略第一个点的起始状态。"""
    out = []
    prev = bits[0]
    for index in range(1, len(bits)):
        current = bits[index]
        if current != prev:
            out.append((index, current))
            prev = current
    return out


def _run_lengths(edges, total):
    """相邻边沿之间的游程长度；首尾两段被块边界截断，不参与拟合。"""
    positions = [0] + [pos for pos, _level in edges] + [total]
    return [positions[i + 1] - positions[i] for i in range(1, len(positions) - 2)]


def _fit_bit_samples(runs, guess, rounds=4):
    """用整数位拟合实际位宽：run ≈ n * spb，返回 (spb, 平均残差, 参与游程数)。"""
    spb, used, residual = float(guess), 0, 0.0
    for _ in range(rounds):
        total_len = total_bits = 0
        count = 0
        for length in runs:
            n = int(round(length / spb))
            if n < 1 or abs(length - n * spb) > MAX_RUN_TOLERANCE * spb:
                continue
            total_len += length
            total_bits += n
            count += 1
        if total_bits <= 0 or count < MIN_RUNS_FIT:
            return None, None, count
        spb = total_len / total_bits
        used, residual = count, 0.0
    dev = 0.0
    for length in runs:
        n = int(round(length / spb))
        if n < 1 or abs(length - n * spb) > MAX_RUN_TOLERANCE * spb:
            continue
        dev += abs(length / spb - n)
    return spb, (dev / used if used else None), used


def _decode_frames(bits, edges, spb):
    """按位中心校验 8-N-1，返回 (有效帧, 坏帧数, 截断帧数, 链式比例)。

    起始位位置由下降沿给出；每一位取位中心那一个采样点（位宽已经拟合过，中心偏差小于
    半个位）。落在已解出的帧里的下降沿直接跳过，避免同一帧被重复计数。

    链式比例是关键判据：真的 UART 是一个字节接一个字节发，相邻帧起点应当正好隔 10 位。
    位序或速率解错时，帧虽然能凑出 8-N-1 的形状，但帧与帧接不上——这正是评审里
    「重复波形能把速率算错几倍」那条反例的防线。
    """
    frames, bad, truncated = [], 0, 0
    starts = []
    next_free = 0
    for pos, level in edges:
        if level != 0 or pos < next_free:
            continue
        if pos + (FRAME_BITS - 0.5) * spb >= len(bits):
            truncated += 1
            continue
        if bits[pos] != 0:                       # 起始位必须是低
            continue
        value = 0
        for i in range(8):
            center = int(pos + (1.5 + i) * spb)
            if bits[center]:
                value |= 1 << i                  # UART 低位先发
        stop = int(pos + 9.5 * spb)
        ok = bool(bits[stop])
        next_free = stop
        if ok:
            frames.append(value)
            starts.append(pos)
        else:
            bad += 1
    if len(starts) < 2:
        chain = 0.0
    else:
        linked = sum(1 for left, right in zip(starts, starts[1:])
                     if abs((right - left) / spb - FRAME_BITS) <= CHAIN_TOLERANCE)
        chain = linked / float(len(starts) - 1)
    return frames, bad, truncated, chain


def _text_quality(frames):
    """(是否像正常日志, 可打印比例, 是否只是重复同一个字节)。"""
    if not frames:
        return False, 0.0, False
    data = bytes(frames)
    text = data.decode("utf-8", "replace")
    if not text:
        return False, 0.0, False
    # 注意：这里刻意不把 U+FFFD 算作坏字符。块的开头是半截帧，解码器要先「对上帧」，开头十几帧
    # 会解成乱码（电脑上用偏标称 1% 的发送端样本试过）；把它们都算坏，这一块就会被整块判掉，
    # 结果从「测到」变成「未检查」。要收紧，得先让解码器丢掉每块开头没对上帧的那一段。
    printable = sum(1 for ch in text if ch.isprintable() or ch in "\r\n\t")
    ratio = printable / len(text)
    repetitive = len(set(data)) <= 1
    structural = any(ch in text for ch in "[]=:,;./-_ \r\n\t") or any(ch.isdigit() for ch in text)
    return (ratio >= MIN_PRINTABLE and structural and not repetitive), ratio, repetitive


# ---------------------------------------------------------------- 接线自检
def signal_stats(raw, order=SPI_BIT_ORDER):
    """不看校准也能说的三件事：采了几个点、有几个边沿、高低比例。

    接线自检用：没有校准文件时至少能回答「这一路上到底有没有波形」。
    它只描述现象（有/没有边沿、游程多长），不猜速率、不判断输入好坏。
    """
    bits = unpack_samples(raw or b"", order)
    total = len(bits)
    if not total:
        return {"samples": 0, "edges": 0, "high_ratio": 0.0, "runs": 0,
                "min_run": 0, "max_run": 0, "level": "empty"}
    edges = _edges(bits)
    runs, current = [], 1
    for index in range(1, total):
        if bits[index] == bits[index - 1]:
            current += 1
        else:
            runs.append(current)
            current = 1
    runs.append(current)
    if not edges:
        level = "constant_high" if bits[0] else "constant_low"
    else:
        level = "toggling"
    inner = runs[1:-1] if len(runs) > 2 else runs      # 首尾被块边界截断，别拿来报最短游程
    return {"samples": total, "edges": len(edges),
            "high_ratio": round(sum(bits) / float(total), 4),
            "runs": len(runs), "min_run": min(inner), "max_run": max(inner), "level": level}


def signal_text(stats):
    """把 signal_stats 写成一句人话，给「未检查」时也能看懂线到底通不通。"""
    stats = stats or {}
    if not stats.get("samples"):
        return "没有采到数据"
    if stats.get("level") == "constant_high":
        return "一直高电平，没有边沿：这一路没波形"
    if stats.get("level") == "constant_low":
        return "一直低电平，没有边沿：这一路没波形（或一直按住/被拉低）"
    return ("%d 个边沿，高电平 %.0f%%，最短游程 %d 点、最长 %d 点"
            % (stats["edges"], stats["high_ratio"] * 100, stats["min_run"], stats["max_run"]))


# ---------------------------------------------------------------- 单块
def _block_fields(block):
    """块可以是一段原始 bytes，也可以是带编号/时间/错误的结构；两种都接受。"""
    if isinstance(block, dict):
        raw = bytes(block.get("raw") or b"")
        return {
            "index": block.get("index"),
            "raw": raw,
            "expected_len": block.get("expected_len"),
            "got_len": block.get("got_len", len(raw)),
            "error": str(block.get("error") or ""),
        }
    raw = bytes(block or b"")
    return {"index": None, "raw": raw, "expected_len": len(raw), "got_len": len(raw), "error": ""}


def calibration_status(calibration):
    """校准能不能用来解码，返回 (status, reason, message)。"""
    if not calibration:
        return "error", "calibration_missing", _message("calibration_missing")
    if not isinstance(calibration, dict):
        return "error", "calibration_invalid", _message("calibration_invalid")
    try:
        rate = float(calibration.get("measured_hz"))
    except (TypeError, ValueError):
        return "error", "calibration_invalid", "校准里没有独立实测采样率（measured_hz）"
    if rate <= 0:
        return "error", "calibration_invalid", "校准的实测采样率不是正数"
    if int(calibration.get("mode", 0) or 0) != 0:
        return "error", "calibration_mode", _message("calibration_mode")
    if int(calibration.get("bits", 8) or 8) != 8:
        return "error", "calibration_bits", _message("calibration_bits")
    order = calibration.get("spi_bit_order") or SPI_BIT_ORDER
    if order not in ("msb", "lsb"):
        return "error", "unsupported_order", _message("unsupported_order")
    return "ok", "", ""


def sample_rate_of(calibration):
    try:
        return float((calibration or {}).get("measured_hz") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def analyze_uart_block(block, calibration, candidates=DEFAULT_CANDIDATES):
    """解一块，返回这块的结论。不做跨块合并，也不看文件名/标签。"""
    fields = _block_fields(block)
    result = {"index": fields["index"], "status": "not_checked", "reason": "",
              "message": "", "candidate": None, "baud_bd": None, "samples_per_bit": None,
              "valid_frames": 0, "bad_frames": 0, "truncated_frames": 0,
              "residual_bits": None, "samples": 0, "edges": 0, "printable_ratio": None,
              "chain_ratio": None, "frames": b""}

    def fail(status, reason, extra=""):
        result.update(status=status, reason=reason, message=_message(reason, extra))
        return result

    status, reason, message = calibration_status(calibration)
    if status != "ok":
        result.update(status="error", reason=reason, message=message)
        return result

    if fields["error"]:
        return fail("error", fields["error"])
    raw = fields["raw"]
    expected = fields["expected_len"]
    if expected is not None and int(expected) != len(raw):
        return fail("error", "length_mismatch", "%d/%d" % (len(raw), int(expected)))

    rate = sample_rate_of(calibration)
    bits = unpack_samples(raw, calibration.get("spi_bit_order") or SPI_BIT_ORDER)
    total = len(bits)
    result["samples"] = total
    if total < FRAME_BITS * MIN_SAMPLES_PER_BIT:
        return fail("error", "short_block", "%d 点" % total)

    edges = _edges(bits)
    result["edges"] = len(edges)
    if not edges:
        # 恒定电平只能说明「本窗口没有边沿」，不能给数值
        result["reason"] = "idle"
        result["message"] = _message("idle", "一直是高" if bits and bits[0] else "一直是低")
        return result
    if len(edges) < MIN_EDGES:
        return fail("not_checked", "insufficient_edges", "%d 个" % len(edges))

    runs = _run_lengths(edges, total)
    passes, failures = [], []
    for candidate in candidates:
        guess = rate / float(candidate)
        if guess < MIN_SAMPLES_PER_BIT:
            failures.append((candidate, "insufficient_sample_rate", 0))
            continue
        if total < FRAME_BITS * guess * 1.2:
            failures.append((candidate, "short_block", 0))
            continue
        spb, residual, used = _fit_bit_samples(runs, guess)
        if spb is None:
            failures.append((candidate, "insufficient_edges", 0))
            continue
        if abs(spb - guess) / guess > MAX_RATE_DEVIATION:
            failures.append((candidate, "rate_mismatch", 0))
            continue
        if residual is None or residual > MAX_FIT_RESIDUAL:
            failures.append((candidate, "rate_mismatch", 0))
            continue
        frames, bad, truncated, chain = _decode_frames(bits, edges, spb)
        plausible, ratio, repetitive = _text_quality(frames)
        detail = {"candidate": candidate, "baud_bd": rate / spb, "samples_per_bit": spb,
                  "valid_frames": len(frames), "bad_frames": bad,
                  "truncated_frames": truncated, "residual_bits": residual,
                  "printable_ratio": ratio, "chain_ratio": chain, "frames": bytes(frames)}
        bad_ratio = bad / float(len(frames) + bad) if (frames or bad) else 0.0
        if not frames and bad:
            failures.append((candidate, "bad_stop_bits", bad))
        elif len(frames) < MIN_FRAMES_PER_BLOCK:
            failures.append((candidate, "insufficient_frames", len(frames)))
        elif bad_ratio > MAX_BAD_RATIO or chain < MIN_CHAIN_RATIO:
            # 帧形状对、但帧与帧接不上，或者一半的帧坏掉：速率/位序解错了，不是这块板的问题
            failures.append((candidate, "frame_errors", len(frames)))
        elif repetitive:
            failures.append((candidate, "repetitive_pattern", len(frames)))
        elif not plausible:
            failures.append((candidate, "implausible_text", len(frames)))
        else:
            passes.append(detail)

    if len(passes) > 1:
        return fail("not_checked", "ambiguous_candidates",
                    "%s" % "、".join("%.0f" % p["baud_bd"] for p in passes))
    if not passes:
        reason = _pick_reason([(name, frames) for _c, name, frames in failures])
        return fail("not_checked", reason or "no_candidate")

    best = passes[0]
    result.update(status="ok", reason="", message="")
    result.update({key: best[key] for key in
                   ("candidate", "baud_bd", "samples_per_bit", "valid_frames",
                    "bad_frames", "truncated_frames", "residual_bits", "printable_ratio",
                    "chain_ratio", "frames")})
    return result


def _pick_reason(failures):
    """从各候选的失败原因里挑一条最该报给用户的。

    failures 是 [(原因, 相关帧数)]。先看哪个候选真的解出了帧（解出帧的候选最有发言权），
    再看原因有多具体（块太短 < 停止位不对 < 帧接不上 < 速率不符 < …），最后才比帧数。
    """
    if not failures:
        return "no_candidate"

    def rank(item):
        reason, frames = item
        specific = (_CANDIDATE_REASON_ORDER.index(reason)
                    if reason in _CANDIDATE_REASON_ORDER else len(_CANDIDATE_REASON_ORDER))
        return (1 if frames > 0 else 0, -specific, frames)

    return max(failures, key=rank)[0]


# ---------------------------------------------------------------- 多块汇总
def _empty_measurement(status, reason, source="", extra="", blocks_total=0, blocks_skipped=0):
    return {
        "schema": SCHEMA,
        "algorithm": ALGORITHM,
        "source": source or "",
        "kind": "uart",
        "status": status,
        "reason": reason or "",
        "message": _message(reason or "no_measurement", extra),
        "used_blocks": [],
        "quality": {"valid_frames": 0, "bad_frames": 0, "residual_bits": None,
                    "blocks_total": blocks_total, "blocks_used": 0,
                    "blocks_skipped": blocks_skipped},
        "values": {},
    }


def _median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[middle])
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def measure_uart(blocks, calibration):
    """汇总多块，输出固定结构的结果。成功给连续估值，证据不足一律清空 values。"""
    blocks = list(blocks or ())
    source = ""
    if isinstance(calibration, dict):
        source = str(calibration.get("source") or "")
    status, reason, message = calibration_status(calibration)
    if status != "ok":
        out = _empty_measurement("error", reason, source, blocks_total=len(blocks))
        out["message"] = message
        return out
    if not blocks:
        return _empty_measurement("error", "no_blocks", source)

    block_bytes = calibration.get("block_bytes")
    analysed, skipped, errors, reasons = [], 0, [], []
    for block in blocks:
        fields = _block_fields(block)
        one = analyze_uart_block(block, calibration)
        if block_bytes and fields["expected_len"] and int(block_bytes) != int(fields["expected_len"]):
            one.update(status="error", reason="calibration_mismatch",
                       message=_message("calibration_mismatch"))
        if one["status"] == "ok":
            analysed.append(one)
        else:
            skipped += 1
            reasons.append((one["reason"], one["valid_frames"] or one["bad_frames"]))
            if one["status"] == "error":
                errors.append(one["reason"])

    quality = {"valid_frames": sum(b["valid_frames"] for b in analysed),
               "bad_frames": sum(b["bad_frames"] for b in analysed),
               "truncated_frames": sum(b["truncated_frames"] for b in analysed),
               "residual_bits": (sum((b["residual_bits"] or 0.0) for b in analysed) / len(analysed))
                                if analysed else None,
               "blocks_total": len(blocks), "blocks_used": len(analysed),
               "blocks_skipped": skipped}
    quality["residual_bits"] = round(quality["residual_bits"], 4) if analysed else None

    if not analysed:
        pooled = [(name, 0) for name in errors] + reasons
        reason = _pick_reason(pooled) if pooled else "no_blocks"
        status = "error" if errors and len(errors) == len(blocks) else "not_checked"
        out = _empty_measurement(status, reason, source, blocks_total=len(blocks),
                                 blocks_skipped=skipped)
        out["quality"] = quality
        return out

    candidates = {b["candidate"] for b in analysed}
    if len(candidates) > 1:
        out = _empty_measurement("not_checked", "ambiguous_candidates", source,
                                 blocks_total=len(blocks), blocks_skipped=skipped)
        out["quality"] = quality
        out["used_blocks"] = [b["index"] for b in analysed if b["index"] is not None]
        return out
    if len(analysed) < MIN_BLOCKS:
        out = _empty_measurement("not_checked", "blocks_missing", source,
                                 "%d 块合格" % len(analysed), len(blocks), skipped)
        out["quality"] = quality
        out["used_blocks"] = [b["index"] for b in analysed if b["index"] is not None]
        return out
    if quality["valid_frames"] < MIN_FRAMES_TOTAL or \
            any(b["valid_frames"] < MIN_FRAMES_PER_BLOCK for b in analysed):
        out = _empty_measurement("not_checked", "insufficient_frames", source,
                                 "%d 帧" % quality["valid_frames"], len(blocks), skipped)
        out["quality"] = quality
        out["used_blocks"] = [b["index"] for b in analysed if b["index"] is not None]
        return out

    estimates = [b["baud_bd"] for b in analysed]
    middle = _median(estimates)
    if middle <= 0 or (max(estimates) - min(estimates)) / middle > MAX_BLOCK_SPREAD:
        out = _empty_measurement("not_checked", "block_spread", source,
                                 "%.2f%%" % (100.0 * (max(estimates) - min(estimates)) / max(middle, 1e-9)),
                                 len(blocks), skipped)
        out["quality"] = quality
        out["used_blocks"] = [b["index"] for b in analysed if b["index"] is not None]
        return out

    baud = round(middle, 1)
    return {
        "schema": SCHEMA,
        "algorithm": ALGORITHM,
        "source": source,
        "kind": "uart",
        "status": "ok",
        "reason": "",
        "message": "",
        "used_blocks": [b["index"] for b in analysed if b["index"] is not None],
        "quality": quality,
        "values": {"baud_bd": baud, "bit_us": round(1e6 / middle, 3)},
    }


# ---------------------------------------------------------------- 摘要（给界面/提示词）
def summarize_probe(measurement, receiver_info=None):
    """把测量结果和接收端配置合起来，给界面和模型一份「只说结论」的摘要。

    接收端状态取自现有 SerialProbe.info()；它报不出 ok/baud 时一律“未知”，
    不推断匹配——猜一个「匹配」比说不知道更糟。
    """
    m = measurement if isinstance(measurement, dict) else {}
    status = m.get("status") or "not_checked"
    reason = m.get("reason") or ("no_measurement" if status != "ok" else "")
    values = dict(m.get("values") or {}) if status == "ok" else {}
    quality = dict(m.get("quality") or {})

    receiver = {"known": False, "ok": False, "baud": None, "switched": False}
    if isinstance(receiver_info, dict):
        try:
            baud = int(receiver_info.get("baud") or 0)
        except (TypeError, ValueError):
            baud = 0
        receiver = {"known": bool(baud > 0), "ok": bool(receiver_info.get("ok")),
                    "baud": baud or None,
                    "switched": bool(receiver_info.get("switched"))}

    match = None
    if values and receiver["known"] and receiver["ok"]:
        match = abs(values["baud_bd"] - receiver["baud"]) / float(receiver["baud"]) <= 0.03

    lines = []
    if status == "ok":
        baud = values.get("baud_bd")
        bit_us = values.get("bit_us")
        lines.append("发送实测 %.1f Bd（位宽 %.3f µs）" % (baud, bit_us))
        lines.append("有效帧 %d，用了 %d 块" % (quality.get("valid_frames", 0),
                                               len(m.get("used_blocks") or [])))
    else:
        lines.append("未检查：%s" % reason_text(reason))

    if receiver["known"]:
        lines.append("接收配置 %d Bd%s" % (receiver["baud"], "（自动切换过）" if receiver["switched"] else ""))
    else:
        lines.append("接收配置未知")

    advice = ""
    if match is True:
        advice = "两边速率一致：乱码要另找原因（接线、共地、奇偶校验、数据位、停止位）"
        lines.append("两边速率一致")
    elif match is False:
        advice = "两边速率不匹配：先把接收端改成 %s Bd 再测一次，别改发送端" % _fmt_baud(values["baud_bd"])
        lines.append("两边速率不匹配")
    elif status == "ok":
        lines.append("接收端状态未知，不判断是否匹配")
    else:
        advice = reason_text(reason) if reason else ""

    return {"status": status, "reason": reason, "message": m.get("message") or reason_text(reason),
            "values": values, "quality": quality, "receiver": receiver,
            "match": match, "lines": lines, "advice": advice,
            "algorithm": m.get("algorithm") or ALGORITHM, "source": m.get("source") or ""}


def _fmt_baud(baud):
    return "%.0f" % baud if abs(baud - round(baud)) < 0.5 else "%.1f" % baud


def brief(summary):
    """给模型看的一小段【探针】内容：只有状态、数值和原因，不含原始位流。"""
    if not summary:
        return ""
    lines = list(summary.get("lines") or [])
    if summary.get("advice"):
        lines.append("提示：" + summary["advice"])
    if summary.get("source") == "synthetic":
        lines.append("注意：这是模拟（合成样本）数据，不是真实硬件测量")
    return "\n".join(lines)


# ---------------------------------------------------------------- 波形
def waveform_runs(raw, calibration, max_runs=440):
    """把一块原始采样压成可画的样子：[(电平, 采样点数, 是否含窄脉冲)]。

    点数超过画布像素时按桶降采样，桶内取最长游程的电平，但桶里只要出现过更短的
    反向游程就把 glitch 标上：界面据此画一根细线，窄脉冲不会被平均数抹掉。
    """
    bits = unpack_samples(raw, calibration.get("spi_bit_order") or SPI_BIT_ORDER)
    if not bits:
        return []
    runs = []
    prev = bits[0]
    length = 1
    for value in bits[1:]:
        if value == prev:
            length += 1
        else:
            runs.append([prev, length])
            prev, length = value, 1
    runs.append([prev, length])
    if len(runs) <= max_runs:
        return [(int(level), int(count), False) for level, count in runs]

    per = len(runs) / float(max_runs)
    out = []
    index = 0
    while index < len(runs):
        stop = min(len(runs), int(round(index + per)) or index + 1)
        chunk = runs[index:stop]
        index = stop
        main = max(chunk, key=lambda item: item[1])
        glitch = any(item[0] != main[0] and item[1] < main[1] for item in chunk)
        out.append((int(main[0]), int(sum(item[1] for item in chunk)), bool(glitch)))
    return out


def preview_text(frames, limit=64):
    """把解出的字节变成能直接看的文本，不可打印字符写成 ·。

    只给界面上的「串口分析」页用：不写进记录、不发给模型——原始位流能还原串口内容。
    """
    data = bytes(frames or b"")
    if not data:
        return ""
    text = data.decode("utf-8", "replace")
    text = text.replace("\ufffd", "·")            # 半截 UTF-8 也是「看不懂」，别显示成菱形
    cleaned = "".join(ch if (ch.isprintable() or ch in "\r\n\t") else "·" for ch in text)
    cleaned = cleaned.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    cleaned = " ".join(cleaned.split())
    return cleaned[:limit]


# ---------------------------------------------------------------- 台架核验（校准工具用）
def measure_square(blocks, calibration, min_periods=MIN_SQUARE_PERIODS,
                   max_spread=MAX_SQUARE_SPREAD):
    """已知方波核验：量周期、占空比，并检查**每个周期是不是一样长**。

    只有逐周期等长（极差/中位数 ≤3%）、周期够多（≥10 个）的晶振源才能拿来反推采样率；
    抖动很大就说明它不是稳定时基，直接拒绝，不给数值。不参与 UART 解码。
    """
    status, reason, message = calibration_status(calibration)
    if status != "ok":
        return {"status": "error", "reason": reason, "message": message,
                "hz": None, "duty": None, "periods": 0, "fitted_hz": None,
                "uniform": False, "max_spread": None, "period_samples": None}
    rate = sample_rate_of(calibration)
    periods, duties, flat = [], [], 0
    for block in blocks or ():
        fields = _block_fields(block)
        if fields["error"]:
            continue
        bits = unpack_samples(fields["raw"], calibration.get("spi_bit_order") or SPI_BIT_ORDER)
        edges = _edges(bits)
        rising = [pos for pos, level in edges if level == 1]
        falling = [pos for pos, level in edges if level == 0]
        if not rising:
            flat += 1
            continue
        for left, right in zip(rising, rising[1:]):
            high = next((pos for pos in falling if left < pos < right), None)
            if high is None:                   # 两个上升沿之间没有下降沿：不是方波
                continue
            periods.append(right - left)
            duties.append((high - left) / float(right - left))
    header = {"periods": len(periods), "flat_blocks": flat, "uniform": False,
              "max_spread": None, "period_samples": None, "hz": None, "duty": None,
              "fitted_hz": None}
    if len(periods) < min_periods:
        return dict(header, status="not_checked", reason="insufficient_edges",
                    message="方波周期不足 %d 个（现有 %d 个）：窗口太短、频率太高，或不是方波"
                            % (min_periods, len(periods)))
    period = _median(periods)
    if period <= 0:
        return dict(header, status="not_checked", reason="insufficient_edges",
                    message="量不出周期")
    spread = (max(periods) - min(periods)) / period
    if spread > max_spread:
        return dict(header, status="not_checked", reason="square_not_uniform",
                    message="方波每个周期不一样长：极差 %.2f%% > %.1f%%，不能当独立时基"
                            % (spread * 100, max_spread * 100),
                    max_spread=round(spread, 5), period_samples=round(period, 4),
                    periods=len(periods))
    derived = rate / period
    return {"status": "ok", "reason": "", "message": "",
            "hz": round(derived, 1), "fitted_hz": round(derived, 1),
            "duty": round(_median(duties), 4), "periods": len(periods),
            "flat_blocks": flat, "uniform": True, "max_spread": round(spread, 5),
            "period_samples": round(period, 4)}
