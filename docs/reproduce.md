# 复现

两条路，按手头有没有板子选。

- **没有板子**：在电脑上跑测试、回放别人录好的诊断记录。
- **有板子**：接线、烧故障固件、采集 12 组照片和串口、跑三组对比。

下面所有命令都在仓库根目录执行。仓库是 `https://github.com/hzeyu3958-cloud/embedeye-pineacam`。
例外只有一处：抓串口的脚本用板上的 `maix` 库，要拷到板子上跑（见路线二第 5 步）。

---

## 路线一：没有板子（电脑上回放）

### 1. 装环境

Python 3.10 以上（Windows / macOS / Linux 都行）：

```bash
pip install -r requirements.txt
```

板子上的 `maix`、`numpy`、`aplay` 由系统镜像提供，电脑端不需要。

### 2. 先跑测试

不需要板子、不需要 API Key、不联网：

```bash
python -m pytest tests -q
```

预期全部通过（当前 347 条）。测试用 `tests/fake_maix/` 的桩代替摄像头、屏幕和触摸，
所以 `apps/embedeye` 的整个流程——录音、拍照、路由、检索、请求、解析、落盘、串口、复位——
都能在电脑上跑。**注意：这些测试都没有上真机**，`maix` 是假的。

单独看某一块：

```bash
python -m pytest tests/test_t1_pipeline.py -q     # 诊断流程（纯函数，不碰 maix）
python -m pytest tests/test_t3_records.py -q      # 记录落盘和回放
python -m pytest tests/test_t4_cases.py -q        # 12 个用例的完整性（问题里不许出现串口内容）
python -m pytest tests/test_t7_checkup.py -q      # 整板体检：四项本地判定 + 板端展示
python -m pytest tests/test_t7_identify.py -q     # 指着问：路由不抢已有意图、照片送到模型
python -m pytest tests/test_t8_firmware.py -q     # 固件真编译（要 arm-none-eabi-gcc，没装就跳过）
python -m pytest tests/test_t9_reset.py -q        # 自动复位：电平极性、等新 [boot]、等 5 秒、重拍、两次结果、结论措辞
python -m pytest tests/test_t10_watch.py -q       # 主动发现：串口异常自己提示并念出来、录音前先停播、不刷屏
python -m pytest tests/test_probe_decode.py -q    # 信号探针：盲测精度，以及各种「不该报数」的拒绝用例
python -m pytest tests/test_probe_hw.py -q        # 探针采集层：互斥/预算/取消、校准核验、每个原因码都有文案
python -m pytest tests/test_probe_app.py -q       # 探针界面：按钮、语音、没有校准时照样做接线自检
python -m pytest tests/test_probe_tools.py -q     # tools/spi_probe.py：模拟、校准拒签、留存证据
python tools/test_kb.py                           # 知识库检索自测
```

固件单独编一遍（不需要 STM32 HAL 包，用 `firmware/stub/` 的假头文件，按 `-Os` 核对
F07 的栈数组有没有被优化掉）：

```bash
python tools/fw_compile_check.py                  # 0..11 每个 FAULT_ID 都编，带警告就算失败
python tools/fw_compile_check.py --ids 0 7 --keep
```

### 3. 回放一条记录

```bash
python tools/replay.py samples/records/<目录名>
```

- 默认 `--offline`：重新解析记录里的 `response.txt`，和 `answer.json` 逐字段比对，
  一致就打印「与 answer.json 完全一致」，不一致打印差在哪个字段并以退出码 1 结束。
- `--live`：用记录里的原照片和串口重新请求模型，需要 Key，结果另存到
  `<记录目录>/replay-<时间戳>/`，**不覆盖**原记录。

一条记录是六个文件：

```
meta.json      问题、意图、模型名、波特率、耗时、提交号
photo.jpg      当时发给模型的原图
serial.txt     当时的串口快照（可能为空）
messages.json  实际发出去的消息和命中的知识库条目
response.txt   模型原始回复
answer.json    解析后的结论 / 原因 / 步骤 / 口播
```

### 4. 示例记录从哪来

`samples/records/` 里要放至少一条**真实**记录。仓库现在还没有，因为记录必须来自真实的模型调用，
本仓库不提交编造的对话（合成数据只会标 `synthetic: true` 并排除在评测之外）。
采集方法就是路线二的第 5 步：在板子上问一次，把记录目录整个拷过来。

---

## 路线二：有板子

### 1. 买齐物料、接好线

- 物料：`docs/bom.md`
- 接线：`docs/wiring.md`（串口必接；NRST 自动复位建议一起接，见下一节）

接完先烧**正常固件**（`FAULT_ID=0`）自检，三件事都满足再往下走：

1. 板载 PC13 每 500ms 闪一次。
2. 相机能收到 `[boot] STM32F103C8T6 HAL, SYSCLK=72000000Hz, UART=115200`。
3. 外接 LED 反向跟着闪，OLED 每 2 秒黑白翻转。

#### 可选：接上 NRST 自动复位

不接也能跑，只是每换一个用例要手按复位键。接法见 `docs/wiring.md` 第 5 节
（相机 GPIO → NPN 三极管 → 目标板 NRST，**不要**直连；GPIO **平时输出低**、
复位时才给高，基极 10k 下拉到地），然后在配置里打开：

```json
{ "ee_reset_pin": "A23", "ee_reset_hold_ms": 150, "ee_reset_recheck_s": 5.0 }
```

或者用环境变量 `PINEACAM_EE_RESET_PIN=A23`（`PINEACAM_EE_RESET_RECHECK_S` 只为自测调小）。
没配 `ee_reset_pin` 时这一功能完全不碰 GPIO。

复位之后不是马上复查：

- 先等串口里出现**新的** `[boot]`（上限 4 秒）；
- 再等 `ee_reset_recheck_s`（默认 5 秒）——F06 要跑 3 秒才进 HardFault，松手就查会把坏的看成好的；
- 重新拍一张照片再查：要循环读帧直到相机真的出图、并且开机满 `ae_settle_s`（1.2 秒，等曝光稳定），
  灯亮不亮、屏幕有没有显示看的是这一张（拍不到就不判这两项，不拿旧图充数）；
- 两次结果都留着：页面上先列「复位前」，再列「复位后」；记录的 `meta.json` 里
  `checkup_before` / `checkup_after` 各一份。F08 这种按键才触发的故障，复位后就正常了，
  但第一次查到的异常不会被抹掉；
- 结论分两种情况：复位后没有异常才写「暂时正常，复位前出现过 XX 异常」；复位后仍有异常写
  「故障仍然存在」，说明复位没解决。两种情况都写进提示词，本地也有兜底（模型漏了会补、说反了不补）。

### 2. 编译烧录故障固件

步骤、CubeMX 配置、`FAULT_ID` 对照见 `firmware/README.md`。**第一次用之前，先在 CubeMX 生成的
Makefile 里改两处**（只改一次，否则下面切 `FAULT_ID` 的命令全部无效）：

```make
# 1. CubeMX 默认的 Makefile 不认 CFLAGS_EXTRA，命令行传进去会被悄悄丢掉，
#    FAULT_ID 一直是 0，烧进去的是正常固件。先让它生效：
CFLAGS += $(CFLAGS_EXTRA)

# 2. 两个新增的源文件加进 C_SOURCES（CubeMX 只列了自己生成的文件）：
C_SOURCES += Core/Src/faults.c \
             Core/Src/oled_ssd1306.c
```

`CFLAGS += $(CFLAGS_EXTRA)` 要放在 Makefile 里 `CFLAGS = ...` 那几行**之后**（CubeMX 把它写在
`Debug`/`Release` 配置块里），放前面会被后面的赋值覆盖。`Core/Inc` 本来就在 `C_INCLUDES` 里，
头文件不用动。改完 `make` 一次，确认 12 个故障都能编过。

之后每换一个故障：

```bash
python tools/fw_compile_check.py --ids 3     # 先在电脑上编一遍（stub HAL），确认 FAULT_ID 写对了
make clean                                   # 必须：make 只看文件时间戳，不 clean 会沿用上一个 FAULT_ID 的 .o
make CFLAGS_EXTRA="-DFAULT_ID=3"             # 0 是正常固件（N01/N02），3 对应 F03
st-flash write build/<工程名>.bin 0x08000000
```

**怎么确认故障真的编进去了**：`make` 输出里每个 `.c` 的编译行都应带 `-DFAULT_ID=3`；烧完再看串口，
F03 的启动日志里会出现 `oled addr=0x3D`，`FAULT_ID=0` 的固件没有这一行。`tools/fw_compile_check.py`
只用假头文件检查语法和 `-Os` 下的优化行为，**它不产出可烧录的 bin**，不能代替这一步。

### 3. 部署 EmbedEye

首次使用（免密、借网络、写 Key、部署）见根目录 `README.md` 的「首次使用」。
这一轮只需要确认部署后首页能进 EmbedEye。

### 4. 确认串口

相机端默认 `/dev/ttyS4`、115200，引脚 `A21/A22`。板子打 9600 时相机会自动往上试，
实际速率记在记录的 `meta.json`（`serial_baud`、`serial_baud_switched`）。

想手工确认：在板子上跑一次 EmbedEye，界面顶部出现串口提示条就说明读到了。

### 5. 采集 12 组数据

每个用例的流程都一样，只是 `FAULT_ID` 和接线动作不同：

1. 按表格编译烧录 `FAULT_ID`（换之前先 `make clean`，见上一节）。
2. 按「额外动作」接好线，**手动按一下目标板的复位键**。自动复位只在说“帮我检查一下这块板”（体检）
   时才触发，按用例问题提问**不会**重启板子——不手动复位，串口缓冲里还留着上一个用例的日志，
   `serial.txt` 就是两套混在一起。
3. 在 EmbedEye 里对着板子按 `case.yaml` 的问题提问一次。
4. 把记录里的 `photo.jpg` 和 `serial.txt` 拷到 `testcases/<编号>/`。

采集前记得关掉串口自动切速率（`ee_serial_auto_baud: false`），否则 F01 会被悄悄修好，
C 组拿到的就不是乱码了。

串口也可以按固定速率单独抓一份。脚本用的是板上的 `maix` 库，**要在板子上跑，不在电脑上**；
而且**先退出 EmbedEye**——它也占着 `/dev/ttyS4`，两个程序同时开会各拿到一部分字节。

```bash
# 电脑上：把脚本拷到板子
scp tools/capture_serial.py root@10.113.34.1:/root/

# 板子上（EmbedEye 已退出）：按固定速率原样读 8 秒（默认 /dev/ttyS4、115200；只需接 A22）
ssh root@10.113.34.1 "python3 /root/capture_serial.py --seconds 8 --out /root/serial.txt"

# 脚本开始读之后再按一次目标板的复位键，[boot] 那行才会落在 8 秒的窗口里

# 电脑上：拷回用例目录
scp root@10.113.34.1:/root/serial.txt testcases/F01/serial.txt
```

`--baud` **不要跟着板子改**，默认 115200 就是接收端的速率：F01 的板子按 9600 发，用 115200 读
才得到乱码；改成 9600 反而读出一段正常文字，这个故障就没了。其它用例板子本来就是 115200。

| 用例 | FAULT_ID | 额外动作 |
|---|---|---|
| F01 | 1 | 无（固件把串口改成 9600） |
| F02 | 2 | PB1 接 LED + 1k |
| F03 | 3 | 接 **0x3C** 的 OLED（固件把从机地址写错成 0x3D；接 0x3D 模块反而正常，故障就没了） |
| F04 | 4 | PB0 接按键到 GND |
| F05 | 5 | PB0 接按键到 GND |
| F06 | 6 | 无（上电 3 秒后进 HardFault） |
| F07 | 7 | 无（需开启 FreeRTOS） |
| F08 | 8 | 接按键；需开启 FreeRTOS |
| F09 | 9 | **拔掉 OLED 的 GND** |
| F10 | 10 | **把外接 LED 正负极对调** |
| N01 | 0 | 正常接线 |
| N02 | 0 | 正常接线 |

板子上的记录在 `/maixapp/apps/embedeye/data/records/<时间戳>_board/`，拷法：

```bash
ssh root@10.113.34.1 "ls -t /maixapp/apps/embedeye/data/records | head -5"
scp root@10.113.34.1:/maixapp/apps/embedeye/data/records/<时间戳>_board/photo.jpg  testcases/F01/photo.jpg
scp root@10.113.34.1:/maixapp/apps/embedeye/data/records/<时间戳>_board/serial.txt testcases/F01/serial.txt
```

拷完立刻检查这四条，不合格就重采：

- [ ] `photo.jpg` 里没有 `FAULT_ID`、用例编号、目录名、人脸。
- [ ] 照片拍到了这个用例的关键位置（LED / 按键 / OLED / 接线）。
- [ ] `serial.txt` 非空。F10 例外：它的日志本来就正常。
- [ ] 同一个用例的 A/B/C 三组共用这一张照片和这个问题。

### 6. 跑三组对比

```bash
export MODELBEST_API_KEY=xxx            # PowerShell: $env:MODELBEST_API_KEY="xxx"
python tools/eval.py run --dry-run      # 先看计划：12 × 3 × 3 = 108 次
python tools/eval.py run
```

- 结果写到 `eval/run-<时间>/`，每次调用一个 json。
- 中断了重跑同一条命令就是断点续跑。
- 缺照片的用例整组跳过，缺串口的只跳过 C 组，报告里会列出来。
- Key 不会写进任何结果文件。

### 7. 盲评打分

```bash
python tools/eval.py sheet eval/run-<时间>
```

生成两份表：`blind.csv`（打乱顺序的三份答案，没有组名）和 `blind.key.csv`（答案编号对应哪组）。
**打分时只看 `blind.csv`**，按 1-5 分填「定位准确」「可执行」「无编造」，留空表示没评。
然后在终端汇总：

```bash
python tools/eval.py score eval/run-<时间>/blind.csv eval/run-<时间>/blind.key.csv
```

`score` 只对人工填的分数求平均，不替人判断答案好不好。
`report.md` 里也没有质量分——那是刻意的。

### 8. 归档

把 `eval/run-<时间>/` 提交（json 很小），连同填好的 `blind.csv`。
提交前确认：没有 Key、没有 Token、没有拍到人脸。

---

## 复现检查表

| 检查项 | 命令 | 期望 |
|---|---|---|
| 电脑端流程 | `python -m pytest tests -q` | 全部通过（347 条） |
| 固件能编过 | `python tools/fw_compile_check.py` | 12 个 FAULT_ID 全编过、零警告 |
| 知识库 | `python tools/test_kb.py` | 检索命中列表与改动前一致 |
| 回放 | `python tools/replay.py samples/records/<目录>` | 「与 answer.json 完全一致」 |
| 用例完整 | `python -m pytest tests/test_t4_cases.py -q` | 12 个用例齐全、问题里没有答案 |
| 评测计划 | `python tools/eval.py run --dry-run` | 108 次调用，缺数据的用例被列出 |
| 三组结果 | `python tools/eval.py run` | `eval/run-<时间>/` 下有 108 个 json |
| 盲评 | `python tools/eval.py score ...` | 打印 A/B/C 三组的平均分 |

## 现在还缺的（必须人来做）

1. 固件只用 `firmware/stub/` 的假头文件编过（12 个 `FAULT_ID`、-Os、零警告），
   **没有接真 HAL 链接、没有烧录、没有在板子上跑过**。
2. 12 个用例的 `photo.jpg` 和 `serial.txt` 还没有，`testcases/` 里只有 `case.yaml`。
3. `samples/records/` 里还没有真实的回放记录。
4. 盲评没有打分，`eval/` 里没有结果。
5. 自动复位和主动发现都没上真机：三极管接法（平时低、复位给高）、脉冲宽度、`[boot]` 后等 5 秒够不够、
   复查时相机多久才出图（`PHOTO_WAIT_S=3s`）、1.2 秒曝光够不够白平衡、主动播报会不会被环境噪音盖住，
   都得实测再定。语音这一轮也有改动（提问前先停掉播报，免得被自己录进去），同样只在电脑端测过。

这五件事没做完之前，仓库里能验证的只有电脑端流程：347 条测试、固件离线编译、知识库自测、回放逻辑。
上真机先确认三件事：串口能读到数据、复位能让板子重启、体检结果和实物对得上。三件都通了再拍视频。
