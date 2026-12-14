"""电脑端样本生成器：按真实时间采样合成 UART 波形块。

只给测试、台架和 `tools/spi_probe.py simulate` 用。它**不知道**解码器怎么算，
也不从 `embedeye.probe` 里取任何常量：答案只来自这里的 `baud` / `fs` 参数，
两边各自独立，才测得出解码器有没有算对。

关键点：采样按「位边界时刻 = 整数 / baud」直接求，所以 8.68 点/位就是 8.68，
不会被四舍五入成 9 点/位（那样 115200 会算成 96100 左右，误差 0.9% 看不出来，
但 2 MS/s 下就成了真错）。
"""
import random

# 一段有结构、有大小写、有数字和方括号的日志：解码器要靠这些判断「像不像正常日志」
LOG = (b"[dbg] led=1 key=0\r\n"
       b"[boot] UART1 115200 ready SYSCLK=72000000\r\n"
       b"[dbg] RCC->APB2ENR=0x00000004\r\n"
       b"[dbg] HAL_Init ok\r\n")


def frame_bits(data, stop_low=False):
    """把一个字节串展开成 8-N-1 的位序列（低位先发）：[(电平)]。"""
    out = []
    for byte in bytes(data):
        out.append(0)                            # 起始位
        for bit in range(8):
            out.append((byte >> bit) & 1)        # 数据位：低位先发
        out.append(0 if stop_low else 1)         # 停止位
    return out


def timeline(data, idle_bits=0.0, stop_low=False, gap_after=None, gap_bits=0.0):
    """把字节串压成 [(电平, 持续位数)]，可选在指定字节后插一段空闲高（模拟断档）。"""
    segments = []

    def push(level, length):
        if length <= 0:
            return
        if segments and segments[-1][0] == level:
            segments[-1][1] += float(length)
        else:
            segments.append([level, float(length)])

    if idle_bits:
        push(1, int(idle_bits))
    for index, byte in enumerate(bytes(data)):
        push(0, 1)                               # 起始位
        for bit in range(8):
            push((byte >> bit) & 1, 1)           # 数据位：低位先发
        push(0 if stop_low else 1, 1)            # 停止位
        if gap_after is not None and gap_bits and index == gap_after:
            push(1, gap_bits)
    return segments


def _merge(segments):
    """合并相邻同电平段，减少采样时的查找次数。"""
    out = []
    for level, length in segments:
        if length <= 0:
            continue
        if out and out[-1][0] == level:
            out[-1][1] += length
        else:
            out.append([level, float(length)])
    return [(level, length) for level, length in out]


def sample_bits(segments, start_bits, count, samples_per_bit):
    """从时间线的 start_bits 处开始采 count 个点，返回 bytes（每个点 0/1）。

    第 k 个点对应位刻度 start_bits + k / samples_per_bit；边界落在整数位上，
    所以分数位宽原样保留。
    """
    bounds, total = [], 0.0
    for level, length in _merge(segments):
        total += length
        bounds.append((total, level))
    out = bytearray(count)
    index = 0
    for k in range(count):
        position = start_bits + k / samples_per_bit
        if position >= total:
            out[k] = 1                           # 时间线走完就是空闲高
            continue
        while index < len(bounds) - 1 and bounds[index][0] <= position:
            index += 1
        out[k] = bounds[index][1]
    return bytes(out)


def pack(samples, order="msb"):
    """把 0/1 采样点打包成字节；order 是 SPI 字节内的采样顺序。"""
    if order not in ("msb", "lsb"):
        raise ValueError("order must be msb or lsb")
    length = len(samples) // 8
    out = bytearray(length)
    for i in range(length):
        chunk = samples[i * 8:(i + 1) * 8]
        value = 0
        if order == "msb":
            for bit in chunk:
                value = (value << 1) | bit
        else:
            for shift, bit in enumerate(chunk):
                value |= bit << shift
        out[i] = value
    return bytes(out)


def make_blocks(text=LOG, baud=9600.0, fs=1e6, block_bytes=4096, blocks=3, seed=7,
                stop_low=False, gap_bits=0.0, gap_after=None, phase_bits=None,
                order="msb", cut_tail=None):
    """生成若干块原始采样。

    返回 [{"index", "raw", "expected_len", "got_len", "started_ns", "ended_ns", "error"}]。
    块与块之间留一小段盲区（默认 2 位），不假装连续采集。
    """
    rng = random.Random(seed)
    samples_per_bit = float(fs) / float(baud)
    count = int(block_bytes) * 8
    data = bytes(text)
    bits_per_repeat = max(1, len(data) * 10)
    needed = int((blocks * count) / samples_per_bit) + int(bits_per_repeat)
    repeats = int(needed / bits_per_repeat) + 2
    segments = timeline(data * repeats, stop_low=stop_low,
                        gap_after=gap_after, gap_bits=gap_bits)
    start = rng.uniform(0.25, 1.75) if phase_bits is None else float(phase_bits)
    out, stamp = [], 0
    for index in range(int(blocks)):
        samples = sample_bits(segments, start, count, samples_per_bit)
        raw = pack(samples, order)
        if cut_tail:
            raw = raw[:int(cut_tail)]
        out.append({"index": index + 1, "raw": raw, "expected_len": len(raw),
                    "got_len": len(raw), "started_ns": stamp,
                    "ended_ns": stamp + int(count / float(fs) * 1e9), "error": ""})
        start += count / samples_per_bit + (float(gap_bits) if gap_bits else 2.0)
        stamp = out[-1]["ended_ns"]
    return out


def constant_block(level=1, block_bytes=4096, index=1):
    """恒定电平块：没有边沿，用来说明「本窗口没信号」。"""
    value = 0xFF if level else 0x00
    return {"index": index, "raw": bytes([value]) * int(block_bytes),
            "expected_len": int(block_bytes), "got_len": int(block_bytes),
            "started_ns": 0, "ended_ns": 0, "error": ""}


def idle_block(level=1, block_bytes=4096, index=1):
    return constant_block(level=level, block_bytes=block_bytes, index=index)


def broken_stop_bits(baud=9600.0, fs=1e6, block_bytes=4096, blocks=3, seed=3):
    """停止位被压低：8-N-1 校验必须失败，不能当有效帧。"""
    return make_blocks(baud=baud, fs=fs, block_bytes=block_bytes, blocks=blocks,
                       seed=seed, stop_low=True)

def calibration(fs=1e6, block_bytes=4096, source="synthetic", **extra):
    """一份校准快照。source=synthetic 时只用于模拟，不能签发硬件校准。"""
    out = {"format": 1, "id": "synthetic-%d" % int(fs), "source": source,
           "board": "synthetic", "software": "probe_synth", "pin": "B19",
           "spi_id": 2, "mode": 0, "bits": 8, "spi_bit_order": "msb",
           "uart_data_order": "lsb", "block_bytes": int(block_bytes),
           "requested_hz": float(fs), "measured_hz": float(fs),
           "time_order_verified": True, "verified": True,
           "created": "2026-12-14T00:00:00", "note": "合成样本，不是硬件校准"}
    out.update(extra)
    return out


def true_baud(baud, fs=1e6):
    """生成时用的实际速率；测试拿它当参考值，不读解码器的任何常量。"""
    return float(baud)
