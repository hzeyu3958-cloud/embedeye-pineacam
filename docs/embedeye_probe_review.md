# EmbedEye 信号探针技术评审

2026-12-14 · 设计评审，未上板 · [修订规格](embedeye_probe_spec_revised.md) · [需求与开发计划](embedeye_probe_plan.md)

**建议有条件推进阶段 A，先验证 PA9 波特率测量。** 如果探针能在串口乱码时独立测到发送端速率，学生就能看到位宽、算出波特率，并与接收设置对照。现有软件已能自动试速，新增价值在于提供可复核的电气证据。若只能猜常用档位，保留现有串口方案更合算。

按附件的 2027-01-05 止损日和 01-15 截稿日安排。先跑通真机串口和复位。若探针验证失败，参赛版继续交付原诊断流程，第二块 F103 另立验证任务。阶段 B 和专用采集板不占用本轮交付时间。

## 四个评审问题

### 1. AX630C 的 SPI 会停顿吗

**尚无目标板时序证据。** 查看 [MaixCDK 的 SPI 实现，提交 2bfcbdb](https://github.com/sipeed/MaixCDK/blob/2bfcbdb27c5ab87e35111b2f28bdd72f641bdc2e/components/peripheral/port/linux_common/maix_spi.cpp)，等长收发提交一个 `spi_ioc_transfer`，调用一次 `SPI_IOC_MESSAGE(1)`，`delay_usecs=0`。这排除了该实现逐字节调用 Python 的开销。内核分段、FIFO 补充、时钟分频和具体 DMA 路径仍需实测。未找到可据此建议的 MaixPy DMA 调参值。

还要查**字节顺序**。上述实现的 MaixCAM2 分支在长度大于 50 时，对 4 的倍数逐四字节反序，对其余偶数逐两字节交换，TX 和 RX 都处理。可能是在补偿控制器顺序。回环可能抵消两次变换，单凭回环无法验证时间顺序。应以独立、非对称的已知序列核对，未经实测不要再手动反转。

用外部仪器同时捕获 B20、B19 和可用时的 B21，检查相邻采样沿、每次时钟总数和数据顺序。纯软件时间戳只能描述调用边界。应用层先用单次传输和预分配发送缓冲区，采完再分析。若仍不稳，降频或缩块后重测。需要硬触发或多路同步时，再验证独立采集板。

### 2. 松果 CAM 可以接哪些脚

[松果 CAM 说明](https://github.com/TheNight-Watch/pineacam-docs)给出 MaixCAM2、PMOD 和 MaixPy 4.12.6 的参考环境。以下位置来自 [Sipeed 硬件页](https://wiki.sipeed.com/hardware/zh/maixcam/maixcam2.html)、[标准板引脚图 v1.0](https://wiki.sipeed.com/hardware/assets/maixcam/maixcam2_pins.jpg) 和 [pinmap 源码](https://github.com/sipeed/MaixCDK/blob/2bfcbdb27c5ab87e35111b2f28bdd72f641bdc2e/components/peripheral/port/maixcam2/maix_pinmap.cpp)。左右按官方图看。实物版本、外壳、线束、节点权限和复用冲突待查。

| 资源 | 图示位置与信号 | 决策 |
| --- | --- | --- |
| SPI2 | 左侧 PMOD，B18 MOSI、B19 MISO、B20 SCK、B21 CS1 | 首选。仅 B19 接目标输出，另外三脚也需预留 |
| UART4 | 1.25 mm 6 针，A21 TX、A22 RX | 保留。PA9 接 A22。确认有对应线束 |
| UART2 | 左侧 PMOD，B0 TX、B1 RX | 第二串口首选候选，实测复用、设备节点及回环后再排期 |
| SPI1 | 6 针 A0 MOSI、A1 MISO，右侧 PMOD A4 SCK、A2 CS0 | 跨接口，A2 默认堵孔。勿破坏防呆结构。软件片选需独立验证 |
| 复位 | [现有接线文档](wiring.md)示例 A23 在标准图及所查映射表均未见 | **不要按 A23 直接接线**。核实空闲 GPIO、上电电平及反相三极管电路前，保持配置为空 |

同名 B0/B1 和 PB0/PB1 分属相机和目标板。针座旁的 5 V 标注是电源信息。数字探针只接已确认的 0–3.3 V 共地信号。软件无法靠一位数字输入识别过压、断线或悬空。

### 3. 单次最大长度和实际时钟是多少

两项都待测。[MaixPy 文档](https://wiki.sipeed.com/maixpy/doc/zh/peripheral/spi.html)中的 1.25 MHz 软件 SPI4 限制适用于另一型号。所查 MaixCDK 用收发长度较大者申请缓冲并设置请求速度。板端需记录设备节点和可读时的 `/sys/module/spidev/parameters/bufsiz`，再按[规格第 3 节](embedeye_probe_spec_revised.md)逐档测试。依据 [Linux spidev 文档](https://docs.kernel.org/spi/spidev.html)，不能从该接口直接读出实际线速。

分别报告最大稳定测试长度、首个失败长度和获准用于测量的配置。8192 B 失败不否决合格的 4096 B。若所有档均通过，只能报告已验证下限。一次调用返回 N 字节也不能排除底层短传输，需检查外部时钟计数和已知数据。

### 4. 参赛版要不要做阶段 B

建议延期。MCP3008 读数近似与 Vin/VREF 成正比。若 VREF 和被测供电同源，两者同比下降会掩盖压降，**单加分压也无效**。独立供电的相机 3.3 V 和目标板 3.3 V 也可能有压差，直接测量容易满量程。应先设计独立稳定参考、输入余量和校准流程，再验收 ±0.05 V。B19 上的 ADC 输出还需与目标输出物理隔离。其开发成本暂时高于 F01 实测的演示收益。

## 用合成信号复核原附录

电脑端 Python 3.12，固定 1 MS/s、115200 Bd、8-N-1、4096 B。下表用原附录等价游程计算，最后一列用已知采样率除以估计位宽。它只检验算法，不代表板上发生过停顿。

| 重复发送 | 人为跳过时间 | 有效游程 | 对不齐 | 位宽（点） | 反推 Bd |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0x55 | 0 | 3773 | 0 | 8.6806 | 115199 |
| 0x55 | 87 µs | 3773 | 0 | 8.6806 | 115199 |
| 0xF0 | 0 | 753 | 0 | 43.4024 | 23040 |

第一组反例跳过约一个完整帧，重复波形几乎同相。第二组的低、高电平各持续五位，附录把最短游程误当成一位。即使异常数为零也可能漏掉断档或把速率算错五倍。另有两项实现风险，空读会在 `rx[0]` 报错，收满十个成功样本就停会丢失失败比例。原脚本可用于初筛，不能签署验收。

<details>
<summary>展开复现代码（仅依赖 Python 标准库）</summary>

```python
from itertools import groupby

def analyze(rx):
    bits = "".join(f"{x:08b}" for x in rx)
    runs = [(k, len(list(g))) for k, g in groupby(bits)][1:-1]
    if len(runs) < 20:
        return None
    guess = sorted(c for _, c in runs)[len(runs) // 20]
    short = [c for _, c in runs if c < guess * 9.5]
    bit = sum(short) / sum(max(1, round(c / guess)) for c in short)
    bad = sum(abs(c / bit - round(c / bit)) > 0.25 for c in short)
    return bit, len(short), bad

for x, gap in [(0x55, 0), (0x55, 87), (0xF0, 0)]:
    frame = [0] + [(x >> i) & 1 for i in range(8)] + [1]
    bits = "".join(str(frame[((i + (i >= 16000) * gap) * 115200 // 1000000) % 10])
                   for i in range(4096 * 8))
    rx = int(bits, 2).to_bytes(4096, "big")
    bit, count, bad = analyze(rx)
    print(hex(x), gap, count, bad, round(bit, 4), round(1e6 / bit))
```

</details>

## 对现有固件和应用的影响

| 证据 | 对方案的影响 |
| --- | --- |
| [固件主循环与按键](../firmware/Src/main.c)及[故障开关](../firmware/Inc/faults.h) | 每约 500 ms 翻转 PB1，一周期约 1 s。1 MS/s 下 4096 B 仅覆盖 32.768 ms，512 B 仅 4.096 ms。不能跨盲区拼成一个周期 |
| [F01](../testcases/F01/case.yaml)与[默认配置](../shared/pcamp/config.py) | 自动切速可能先修好乱码。测试时固定接收 115200，单独记录接收设置和实测发送速率 |
| [F05](../testcases/F05/case.yaml) | 正常和无消抖固件都可能有触点抖动。需配合同次按压的独立 `[dbg] key=` 行，排除周期心跳中附带的 key 字段 |
| [固件故障表](../firmware/README.md) | F02 可能浮空，F10 引脚正常而灯反接。低电平、无边沿或正常翻转都无法单独给出灯的根因 |
| [现有评测](../README.md)和[离线回放](../tools/replay.py) | 保持 A/B/C 输入不变。当前离线回放主要核对回答解析，探针需要新增原始块重算和版本校验 |

**评审边界**　已核对 [项目 main 分支的 5cec05c](https://github.com/hzeyu3958-cloud/embedeye-pineacam/commit/5cec05cf90a8ce3f44ee2a20e970220884f7822b)，其 Git 目录树与本地 `ff66eb1` 一致。评审另参考本地 MaixPy 示例 `f4719f7` 和上列公开源码。没有验证实际镜像与源码提交一致，也未验证板端 ADC 可用性。本轮只评审文档和离线算法。
