"""maix.uart 桩：内存假串口，测试直接往里塞数据。"""


class UART:
    def __init__(self, device, baud=115200, **kwargs):
        self.device, self.baud = device, baud
        self.inbox = bytearray()
        self.closed = False

    def write(self, data):
        return len(data)

    def read(self, *args):
        data, self.inbox = bytes(self.inbox), bytearray()
        return data

    def close(self):
        self.closed = True
