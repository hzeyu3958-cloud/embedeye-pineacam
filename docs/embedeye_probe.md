# EmbedEye 单路 UART 探针 · 使用说明

2026-12-14 · 默认关闭 · **电脑端已验证，未上真机**

学生遇到串口乱码，点「测串口」或说「测一下串口波特率」：松果 CAM 从目标板 **PA9** 采一段数字波形，
在本地估算发送速率，和串口接收端的当前配置对照。有效时屏幕上有一段真实波形、位宽和速率；
证据不足时显示「未检查」和原因。**没有模型密钥也能测、能存档、能回放。**

与现有功能的边界：

- 探针**只读**接收配置，不改串口速率、不触发复位、不碰 `ee_serial` 的任何设置；
- 一次只采一根线（PA9），不做 PWM、慢闪 LED、按键抖动、ADC、多路解码；
- 「测串口」是本地测量，不走模型；只有**语音**明确要求测波特率时，才会在测完之后再请模型解释这段结果；
- 合成样本永远标「模拟」，不会签成硬件校准。

## 1. 配置

板上 `/root/pineacam/config.json`：

| 字段 | 默认 | 说明 |
|---|---|---|
| `ee_probe_enabled` | `false` | 探针总开关。**关闭时不初始化 SPI、不读校准文件、界面不出现按钮** |
| `ee_probe_calibration` | `""` | 校准文件路径。空 = 没有校准，点按钮只报「未检查：没有校准文件」 |
| `ee_probe_board` | `""` | 可选：校准里的 `board` 必须和它一致，防止拿别的板子的校准 |
| `ee_probe_software` | `""` | 可选：镜像/MaixPy 版本变了就要重新校准 |

环境变量（调试时用，覆盖配置文件）：

```bash
PINEACAM_EE_PROBE_ENABLED=1
PINEACAM_EE_PROBE_CALIBRATION=/maixapp/apps/embedeye/data/calibration/spi2-1000k.json
```

字符串 `0`、`false`、`off`、空串都按关闭处理。

**开启顺序**：先在台架上跑 `tools/spi_probe.py calibrate` 拿到 `verified=true` 的校准文件，
再打开开关。只有开关、没有校准，按钮会出现但一律「未检查」——这是故意的：未校准不报数。

## 2. 电脑端模拟（不需要板子、不需要密钥）

```bash
python tools/spi_probe.py simulate --baud 9600 --receiver-baud 115200 --out .probe-demo-9600
python tools/replay.py .probe-demo-9600 --offline --probe
```

第一条生成合成波形、跑完整解码、按记录格式存盘，输出形如：

```
模拟（合成样本，不是实测，不能当硬件校准）
发送实测 9600.0 Bd（位宽 104.167 µs）
有效帧 86，用了 3 块
接收配置 115200 Bd
两边速率不匹配
两边速率不匹配：先把接收端改成 9600 Bd 再测一次，别改发送端
```

第二条只用 `probe/raw-*.bin` 和记录里的校准快照重算，`exit 0` 表示复现一致。
换 `--baud 115200 --receiver-baud 115200 --out .probe-demo-115200` 就是「两边一致」的场景。

模拟目录不要提交；`.gitignore` 已经挡掉 `.probe-demo*`。

## 3. 真机工具

### 3.1 接线（断电换线）

| 线 | 说明 |
|---|---|
| 目标板 `PA9` →（串 1 kΩ）→ 相机 `B19`（SPI2_MISO） | 采样输入。PA9 原来到 `A22`（UART4_RX）的线保留，分一路出来 |
| 两边 GND | 必须共地 |
| 两边各自供电 | 只用已知 0–3.3 V 的电路，禁止 5 V、负压、市电、未知电平 |

`B18`（MOSI）、`B20`（SCK）、`B21`（CS1）是**相机自己会输出的脚**，不要接到目标板的任何输出上，
只能接高阻测量仪器。SPI2 主机、模式 0、8 位。

### 3.2 回环自检（先拆掉目标板那条线）

```bash
python tools/spi_probe.py capture --loopback --bench --out bench/loopback-1ms
```

`B18` 经 1 kΩ 接 `B19`，每块一次等长 `write_read`。回环只能证明「长度和顺序对」，
**不能核对时间顺序**（驱动可能对收发都做了字节变换，回环正好抵消）——时间顺序要用外部非对称序列核对。

### 3.3 校准（没有独立时基就不要签）

```bash
# 有独立仪器：给出仪器实测的 SCK，并确认时间顺序已核对
python tools/spi_probe.py calibrate --loopback --freq 1000000 \
    --reference-hz 999987 --time-order-verified \
    --board maixcam2 --software "maixpy 4.12.6" --out bench/cal-1ms

# 只有已知方波：能初筛，但不签正式校准（verified=false）
python tools/spi_probe.py calibrate --loopback --freq 1000000 --square-hz 1000 --out bench/cal-sq
```

工具会打印调用耗时 P50/P99/最大、块间等待 P50/P99/最大、实收/期望字节、失败块数，以及
**吞吐（8N / 调用耗时）**——吞吐包含驱动和调度开销，**不是 SCK 频率**；采样率只认仪器实测值。

校准文件（`calibration.json`）字段：`source`（hardware/synthetic）、`id`、`board`、`software`、
`pin`、`spi_id`、`mode`、`bits`、`spi_bit_order`、`uart_data_order`、`block_bytes`、`requested_hz`、
`measured_hz`、`verified`、`time_order_verified`、`created`、`evidence`、`note`。

应用侧只接受 `source=hardware` 且 `verified` 和 `time_order_verified` 都为真的校准；
`board`/`software` 配了就必须对得上，否则报「校准与当前硬件不一致」。

### 3.4 采集与分析

```bash
python tools/spi_probe.py capture --external --calibration bench/cal-1ms/calibration.json \
    --out bench/run-1ms                                   # 采原始块并尝试测量
python tools/spi_probe.py analyze bench/run-1ms           # 用已保存的原始块复算
python tools/spi_probe.py --help                          # 无参数时只打印帮助，不碰硬件
```

真机入口必须显式给 `--loopback` 或 `--external`，工具不会在两种接线之间自动切换。
没给 `--calibration` 时必须加 `--bench`：台架可以只采原始块，但不会解码报数。

### 3.5 板端部署

`probe.py`、`probe_hw.py` 和别的模块一起部署：

```bash
python tools/board.py deploy embedeye
```

已部署的包在 `/maixapp/apps/embedeye/`，`tools/` 不部署（命令行只在电脑上用）。
真机上是 MaixPy 的 `maix.spi`，SPI2 引脚为 B18/B19/B20/B21。

## 4. 界面

- 预览页：点「测串口」（快捷提问那一行最右边，棕色）。这一行提示里写了接线。
- 采集约 0.2 秒（4 块 × 32.8 ms 名义窗口），总预算 5 秒；期间主按钮变成「取消」，
  点了立刻停并清空结果。
- 结果页：上面是实际采用那一块的数字阶梯波形，下面是横轴说明
  （覆盖时长、每位宽、校准 MS/s）、发送实测、测量质量（有效帧/坏帧/残差）、接收配置、下一步。
- 「未检查」时不显示任何数字，只写原因，例如
  「未检查：没有校准文件：探针要先做一次校准，未校准不报数」。
- 写盘失败会单独显示「未保存：记录写盘失败，这次结果不能回放」。
- 接收端状态读不到时报「未知（串口没读到内容），不判断是否匹配」，**不会推断匹配**。
- 语音说「测一下串口波特率」走同一流程；有模型密钥时测完再请模型解释（模型挂了保留本地结果），
  没有密钥就只显示本地测量。普通「串口乱码怎么办」还走原来的问答。

## 5. 记录与回放

一次测量存一个目录：`data/records/<时间戳>_probe/`

```
meta.json              问题/意图/提交号 + probe 索引
probe/raw-0001.bin     每块原始采样字节（不反序、不拼接、不补零）
probe/meta.json        校准快照、位序、每块文件名/SHA-256/长度/单调时钟 ns/传输错误
probe/measurement.json 算法版本、状态、原因、用到的块、质量统计、数值（+ 当时的摘要）
```

探针记录**没有** `photo.jpg`、`response.txt`、`answer.json`——它本来就没有照片和模型回答。
根 `meta.json` 沿用原目录格式，只多一个 `probe` 键，旧记录（没有 `probe/`）照常加载。

```bash
python tools/replay.py data/records/20261214_120000_probe --offline --probe
```

不碰硬件、不请求模型。块被改过（SHA-256 不符）、缺文件、算法版本对不上、数值有漂移，
都会打印具体原因并返回非零退出码。回放不会改写原记录。

## 6. 怎么关掉

- 配置文件把 `ee_probe_enabled` 设成 `false`（或删掉这一行）：界面不出现「测串口」，
  不初始化 SPI、不读校准文件，原路径（提示词、路由、体检、复位、记录、评测）完全不变。
- 想连按钮一起隐藏但留校准：保持 `ee_probe_enabled=false` 即可，校准文件放着不读。
- 想临时试一次：`PINEACAM_EE_PROBE_ENABLED=0` 启动应用。

## 7. 判定规则（为什么它敢说「未检查」）

1. 每位至少 8 个采样点；校准缺失、模式不是 0、位宽不是 8 位、块长和校准不一致，一律不报数。
2. 从下降沿用「整数位拟合」求实际位宽，输出**连续估值**（例如 9599.9 Bd），不是最近的标称档位；
   候选档位只用来搜索，拟合速率偏离候选 10% 以上直接拒绝。
3. 按位中心验证 8-N-1：起始位低、8 位低位先发、停止位高；剔除截断帧，跳过落在已解帧里的下降沿。
4. 三道结构防线：坏帧比例 > 30%、相邻帧间隔不是正好 10 位（链式比例 < 80%）、
   解出来的内容不像日志文本（可打印比例 < 95% 或只是重复同一个字节）——任一不过就「未检查」。
   这三条专门用来挡住「把最短游程当一位」「重复 0x55/0xF0 也能算出一个速率」这类误判。
5. 至少 2 个合格块、每块至少 3 个完整帧、合计至少 10 帧；块间估值极差/中位数 ≤ 2% 才取中位数。
6. 恒定电平只说明「本窗口没有边沿」，不判断输入坏没坏；短读/空读算采集错误，不补零。
7. 块与块之间**不拼帧**、不跨块算边沿间隔，也不承诺能发现重复波形里的时间断档。

阈值都写在 `apps/embedeye/embedeye/probe.py` 顶部（`MIN_SAMPLES_PER_BIT`、`MIN_BLOCKS`、
`MIN_FRAMES_PER_BLOCK`、`MIN_FRAMES_TOTAL`、`MAX_BLOCK_SPREAD`、`MAX_BAD_RATIO`、`MIN_CHAIN_RATIO` 等），
测试直接引用这些常量取边界。

## 8. 上板待核对（没有实物时这一节全部是待测）

按优先级，做完一项在这一行写结论和证据路径：

- [ ] SPI2 复用：`pinmap.set_pin_function` 对 B18/B19/B20/B21 的返回码；设备节点与 `/sys/module/spidev/parameters/bufsiz`
- [ ] 长度与顺序：48、50、51、52、54、256、512、1024、2048、4096、8192 B 各 10 次，等长且内容一致
- [ ] 字节顺序：用外部非对称序列（含 0x96、0x31、0xE2、0x4B）核对时间顺序，不能只靠回环
- [ ] 时钟：0.25/0.5/1/2 MHz 各试一遍，用独立时基看每块 8N 个采样沿
- [ ] 稳定性：空闲和应用负载各 30 块、循环 60 秒，记录块间等待 P50/P99/最大
- [ ] 已知方波：外部 1 kHz、约 50% 方波，每块 ≥10 个完整周期，频率和占空比误差 ≤3%
- [ ] 被测板：正常固件与 F01 固件，空闲/应用负载各 30 次（共 120 次），参考仪器独立测 TX；
      每组 ≥29 次在 5 s 内报对档位，成功值误差 ≤3%，零错报
- [ ] 接收端对照：固定 115200、关闭自动切速时，卡片要同时显示「发送实测」和「接收配置」

接线前提没核实（排针方向、电平、共地、A23 未确认）之前不要开真机开关。
