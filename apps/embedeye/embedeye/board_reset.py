"""自动复位：给目标板一个 NRST 低电平脉冲，让它重新打印 [boot]。

为什么需要：串口缓冲会一直留着旧日志。上一个用例是 HardFault，换回正常固件后如果不复位，
`[boot]` 还是旧的、HardFault 还在缓冲里，体检就没法确定“现在到底好不好”。先复位、等新的
`[boot]` 出来，再体检，看到的才是当前这一轮。

硬件接法（docs/wiring.md 第 5 节）：相机 GPIO → NPN 三极管/光耦 → 目标板 NRST（低电平复位）。
**不要**把 3.3V 逻辑线长期怼在 NRST 上，中间必须有三极管或光耦。

默认关闭：配置里 `ee_reset_pin` 为空时 available 为 False，一个 GPIO 都不碰。
"""
import logging
import time

log = logging.getLogger("embedeye")

DEFAULT_HOLD_MS = 150          # 拉低多久；NRST 只要几微秒就够，留够余量给三极管
DEFAULT_SETTLE_S = 0.25        # 松开之后先等一下，板子才刚开始跑
DEFAULT_BOOT_WAIT_S = 4.0      # 等新 [boot] 的上限
BOOT_MARK = "[boot]"


def parse_pin(value):
    """把配置值解析成 (引脚名, GPIO 名)。

    支持 "A23"（自动推成 GPIOA23）、"A23=GPIOA23"、["A23", "GPIOA23"]、["A23"]；
    空值返回 ("", "")，表示不接自动复位。
    """
    if not value:
        return "", ""
    if isinstance(value, (list, tuple)):
        parts = [str(item).strip() for item in value if str(item).strip()]
        if not parts:
            return "", ""
        pin = parts[0]
        gpio_name = parts[1] if len(parts) > 1 else ""
    else:
        pin, _, gpio_name = str(value).partition("=")
        pin, gpio_name = pin.strip(), gpio_name.strip()
    if pin and not gpio_name:
        letter = "".join(ch for ch in pin if ch.isalpha()).upper()
        number = "".join(ch for ch in pin if ch.isdigit())
        gpio_name = "GPIO%s%s" % (letter, number) if letter and number else ""
    return pin, gpio_name


def boot_count(text):
    """串口快照里出现了几次 [boot]；用来判断“复位之后有没有真的重新启动”。"""
    return (text or "").count(BOOT_MARK)


class BoardReset:
    """一路 GPIO 的复位脉冲。异常一律吞掉并记在 error 里：复位失败不该影响回答。"""

    def __init__(self, pin="", hold_ms=DEFAULT_HOLD_MS, settle_s=DEFAULT_SETTLE_S,
                 gpio_module=None, pinmap_module=None, sleep=None):
        self.pin, self.gpio_name = parse_pin(pin)
        self.hold_s = max(0.001, float(hold_ms) / 1000.0)
        self.settle_s = max(0.0, float(settle_s))
        self.gpio_module = gpio_module
        self.pinmap_module = pinmap_module
        self.sleep = sleep or time.sleep
        self.error = ""
        self.count = 0                 # 成功发过几次脉冲（记录用）
        self._device = None

    @property
    def available(self):
        """配置了引脚才算可用；没配的时候所有调用都是空操作。"""
        return bool(self.pin and self.gpio_name)

    def _modules(self):
        """用到的时候才 import maix，电脑上跑测试时不需要它。"""
        gpio = self.gpio_module
        pinmap = self.pinmap_module
        if gpio is None or pinmap is None:
            from maix import gpio as maix_gpio
            from maix import pinmap as maix_pinmap
            gpio = gpio or maix_gpio
            pinmap = pinmap or maix_pinmap
        return gpio, pinmap

    def _pin(self):
        if self._device is None:
            gpio, pinmap = self._modules()
            pinmap.set_pin_function(self.pin, self.gpio_name)
            self._device = gpio.GPIO(self.gpio_name, gpio.Mode.OUT)
            self._device.value(1)                  # 平时保持高电平：不复位
        return self._device

    def pulse(self):
        """拉低 hold_s、松开、等 settle_s；成功返回 True。"""
        if not self.available:
            return False
        try:
            device = self._pin()
            device.value(0)                        # 低电平：复位
            self.sleep(self.hold_s)
            device.value(1)                        # 松开，板子开始跑
            self.sleep(self.settle_s)
            self.count += 1
            self.error = ""
            log.info("已复位目标板（%s 低电平 %dms）", self.pin, int(self.hold_s * 1000))
            return True
        except Exception as exc:
            self.error = "复位失败：%s" % (str(exc)[:80] or type(exc).__name__)
            self._device = None                    # 下次重新初始化，别卡在坏状态
            log.warning("%s", self.error)
            return False

    def wait_boot(self, snapshot, before="", timeout=DEFAULT_BOOT_WAIT_S, interval=0.1,
                  should_continue=None, clock=None):
        """等串口里出现比 before 更多的 [boot]；返回是否等到。

        should_continue 返回 False（比如这次提问被取消）时立刻结束等待。
        """
        if not self.available:
            return False
        clock = clock or time.monotonic
        want = boot_count(before) + 1
        deadline = clock() + max(0.0, float(timeout))
        while True:
            if should_continue is not None and not should_continue():
                return False
            text = snapshot() or ""
            if boot_count(text) >= want:
                return True
            if clock() >= deadline:
                return False
            self.sleep(interval)

    def info(self):
        return {"pin": self.pin, "available": self.available, "count": self.count,
                "error": self.error}
