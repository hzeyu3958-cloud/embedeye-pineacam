"""maix.spi 桩：记录每次 write_read，按预设队列返回数据。"""


class Mode:
    MASTER = 0
    SLAVE = 1


class SPI:
    def __init__(self, spi_id, mode=Mode.MASTER, freq=1000000, polarity=0, phase=0,
                 bits=8, hw_cs=-1, **kwargs):
        self.spi_id = spi_id
        self.mode = mode
        self.freq = freq
        self.polarity = polarity
        self.phase = phase
        self.bits = bits
        self.hw_cs = hw_cs
        self.calls = []                 # [(发送长度, 请求长度)]
        self.responses = []             # 依次返回的数据；用完后返回等长的 0xFF（空闲高）
        self.closed = False

    def write_read(self, tx, length):
        self.calls.append((len(tx), int(length)))
        if self.responses:
            return self.responses.pop(0)
        return b"\xff" * int(length)

    def write(self, data):
        self.calls.append((len(data), len(data)))
        return len(data)

    def close(self):
        self.closed = True
