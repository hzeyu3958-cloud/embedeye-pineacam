"""maix.audio 桩：Recorder 只保存参数，不出数据。"""


class Format:
    FMT_S16_LE = "s16le"


class Recorder:
    def __init__(self, sample_rate=16000, channel=1, format=Format.FMT_S16_LE, block=True):
        self.sample_rate, self.channel, self.format, self.block = sample_rate, channel, format, block
        self.volume_value = None
        self.finished = False

    def volume(self, v):
        self.volume_value = v

    def record(self, *args):
        return None

    def finish(self):
        self.finished = True
