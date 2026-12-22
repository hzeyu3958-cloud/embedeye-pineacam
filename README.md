# EmbedEye 实验助教
<img width="1440" height="797" alt="06fc0204f1ee3b03eeb45ec9231489e5" src="https://github.com/user-attachments/assets/c3e7d5d1-4d0f-449e-8719-418b1cacc2e3" />

松果CAM（Sipeed MaixCAM2，MaixPy 4.12.6）上的实验助教：把开发板和代码放到镜头前，用嘴问一句，
它看画面、读目标板串口、查本地知识库，当场给出结论、原因和检查步骤，还能把这次问答整理成学习笔记。
大模型全部走 MAP 平台（`api.modelbest.cn`），板上负责采集、界面、离线语音识别和播放。

## 解决什么问题

实验课上学生遇到的问题大多是重复的：灯为什么不亮、串口为什么没输出、这段报错什么意思。
EmbedEye 让学生在举手之前先自己问一遍：对着板子和代码说话，它看画面、读目标板串口、查知识库，
给出结论和该检查的地方；助教只需要接手它没答上来的部分。

EmbedEye 把这一步交给摄像头和话筒，学生自己就能问：

- 对着板子说**“帮我检查一下这块板”** → 整板体检，串口、启动日志、指示灯、屏幕四项逐条给结论。
- 对着报错窗口或一段代码问 → 结论、可能原因、检查步骤，屏上分页显示，同时口播结论。
- 手指着一个元件问**“这是什么、接哪”** → 读丝印和封装，说它是什么、在电路里干什么、该接哪。
- 答完点**「笔记」按钮** → 把这几次问答整理成一份学习笔记，存到板上。

## 真机截图

应用在松果CAM2 上的实际界面（480×640 竖屏）。截图只证明下面写明的部分，其余以「真机验证」表为准。

| 首页：预览 + 快捷入口 | 波形页：外部方波信号 |
| --- | --- |
| ![首页](docs/screenshots/home.jpg) | ![波形页](docs/screenshots/probe_waveform.jpg) |
| 证明：应用在真机启动，预览、六个快捷按钮、串口无数据时的提示（「未读到串口：检查目标板 TX→相机 RX，两边共地」）可用。<br>不证明：整板体检（此时镜头没对准目标板，串口也没接）。 | 证明：SPI2 采集的波形能在板上画出；未配置校准文件时只做接线自检（13 个边沿、高电平 53%、最长游程 2514/2524 点），不输出速率数值。<br>不证明：UART 波特率解析（输入是 ESP32 GPIO 方波，不是串口帧）。 |

### ESP32-S3 点灯演示（PlatformIO，工程在 `demo/esp32s3-led/`）

| 补上宏定义后编译通过 | 目标板实物 | 松果CAM 结果页 |
| --- | --- | --- |
| ![编译通过](docs/screenshots/esp32_compile_ok.png) | ![目标板](docs/screenshots/esp32_board.jpg) | ![结果页](docs/screenshots/embedeye_esp32_answer.jpg) |
| 证明：按诊断结论补上 `#define LED_PIN 4` 后，`pio run` 编译通过并生成固件（Flash 8.2%）。<br>不证明：烧录之后 LED 点亮。 | 证明：ESP32-S3 目标板已上电、板载指示灯亮。<br>不证明：外接 LED 的状态——它不在画面里。 | 证明：应用在真机上跑通，结果页分页显示并记录了 1 次问答；画面里没有开发板时，模型直接说「无法判断接线是否正确」并要求补拍，没有编造。<br>不证明：诊断成功——这一轮镜头没拍到板子。 |

## 先看什么

- **接线图**：`docs/wiring.md`。串口只接一根：目标板 `PA9`（TX）→ 相机 `A22`（`UART4_RX`），
  两边共地；`A21` 是 `UART4_TX`（相机往外发），接它收不到数据。NRST 自动复位可选，
  要经 NPN 三极管反相，**不要直连**；OLED、LED、按键的接法也在里面。
- **十分钟跑通**：`docs/reproduce.md`。

## 真机验证

电脑端 `python -m pytest tests -q` 347 条全过。以下功能在真机上跑通：

| 部分 | 已验证内容 |
|---|---|
| 拍照 → 模型 → 分页显示 → 口播、知识库与规则路由 | 真机跑通：点按钮提问这条路径，画面分析、规则路由、96 条本地知识库检索、屏幕分页和 VoxCPM 口播均正常（见上面首页截图） |
| 单路信号探针（波形 / 串口分析） | SPI2 采集在真机跑通：4096 B × 30 块零传输错误、调用 P50 33.0 ms、块间 0.09 ms；外部信号源（ESP32-S3 GPIO 方波）接 B19/`NT`，30 块全部检出边沿，波形在应用内页面正常绘制（见上面波形截图）。接线自检、存档回放可用；未配校准文件时按设计只画波形、不报波特率数值，默认关闭 |
| 编译检查 | `python tools/fw_compile_check.py`：12 个 `FAULT_ID` 全编过、零警告 |
| ESP32-S3 点灯演示（`demo/esp32s3-led/`） | 电脑端 `pio run` 复现了编译报错，按诊断结论补 `#define LED_PIN 4` 后编译通过；真机上对 ESP32-S3 目标板完成一次提问并落记录，镜头没拍到板子时模型如实说「无法判断」，没有编造 |

功能描述与实现一致；配置、接线和复现步骤见下面各节。

## 仓库里还有什么

| 应用 | 目录 | 一句话 |
|---|---|---|
| **EmbedEye 实验助教** | `apps/embedeye/` | 本 README 主要在讲它 |
| 松果之眼 | `apps/pineacam_eye/` | 拍一张，MiniCPM-V 说出看到什么，VoxCPM 念出来 |

## 怎么用

**用法**：首页点「EmbedEye 实验助教」→ 对准要问的东西 → 点「提问」说出问题（说完停顿一下自动结束），或点四个快捷按钮（接线检查 / 报错分析 / 代码解释 / 下一步）；打开信号探针（`ee_probe_enabled`）后，串口乱码时还可以点最右边的「波形」「串口分析」→ 屏幕分页显示「结论、可能原因、检查步骤」，同时口播结论 → 点「再问」继续追问 → 点「笔记」把本次问答整理成学习笔记（存在板子 `/maixapp/apps/embedeye/data/notes/`）。

两个设计成语音直接触发的入口：说**“帮我检查一下这块板”**做整板体检；手指着一个元件问**“这是什么、接哪”**做元件识别。两者与快捷按钮走同一条诊断路径。

**处理流程**（一次提问）：

```
语音 ─► SenseVoice 离线识别（板上 NPU，约 1.3s）─┐
快捷按钮 ────────────────────────────────────────┤
                                                  ▼
拍照 1280x720 ─► 关闭摄像头 ─► 规则路由（8 类）─► 知识库检索（96 条，本地）
                                                  ▼
                     MiniCPM-V-4.7-35B-A3B：画面 + 问题 + 知识库 + 最近问答 ─► 结论 / 原因 / 步骤 / 口播
                                                  ▼
                              屏幕：完整回答分页显示      扬声器：VoxCPM2 口播结论
```

- **八个功能**：电路接线检查、代码解释、编译/运行报错分析、实验步骤引导、FreeRTOS 调试、学习笔记生成、整板体检、元件识别。
- **整板体检**：说“帮我检查一下这块板”，界面依次显示“查串口… / 查启动日志… / 看指示灯… / 看屏幕…”，本地判完四项再交给模型出结论。串口有没有数据、波特率对不对、`[boot]` 行和 SYSCLK、`led=` 有没有翻转、`oled ret=` 是多少都在板子上判；灯到底亮不亮、屏幕有没有显示只能看照片，所以这两项交给模型并标“待看图确认”。结果页四项逐条配色：异常红、正常绿、待看图确认黄。体检不检索知识库。
- **指着问**：手指着一个元件问“这是什么、接哪”，模型先判断手指落在哪里，再读丝印和封装，说它是什么、在电路里的作用、该接到哪、方向怎么认；看不清就说看不清，不猜型号。这条规则不会抢走“这个报错是什么意思”“解释一下这段代码”“这个怎么接”这些已有意图。
- **波形 / 串口分析（信号探针，默认关闭）**：串口乱码时点「波形」或说“测一下串口波特率”，相机从目标板 PA9 采一段数字波形：波形页画阶梯波形、报**发送端实际速率和位宽**，再和接收端当前配置对照；串口分析页给逐块统计（边沿数、高低比例、最短游程、有效帧）和解出的字节预览（只在本机显示，不上传模型）。**没校准时也照采**，只显示波形和「接线自检」，不给任何数值。证据不足时只说“未检查”和原因；没有模型密钥也能测、能存档、能回放。接线、校准、模拟和上板核对项见 `docs/embedeye_probe.md`。
- **主动发现**：不用开口，预览页每秒看一眼串口最后一段。板子进 HardFault、任务栈溢出、断言失败、OLED 没起来、或串口全是乱码时，屏幕上自己冒一行提示**并开口念出来**（同一条线索 60 秒内只提一次，正在提问/录音时不插嘴）。只扫最后一个 `[boot]` 之后的内容，所以复位恢复正常后旧日志不会再报警。
- **自动复位**：体检判出异常时，先让目标板重启一次，等它重新打印 `[boot]`、再等 5 秒（F06 要 3 秒才进 HardFault），重新拍一张照片（循环等相机出图、等曝光稳定）后体检，页面上「复位前 / 复位后」两段都留着，结论写「暂时正常，复位前出现过 XX 异常」（复位后还有异常就写「故障仍然存在」）——复位能修好的假异常看得见，按键才触发的故障也不会被抹掉。GPIO 平时输出低、复位时才给高（中间串 NPN 三极管），没配引脚时这一步自动跳过。**只有体检会复位**：按“这个报错什么意思”这类问题提问不会重启目标板，所以采集用例数据时仍要每个用例手动按一次复位键。
- **记忆体**：保留最近 3 轮问答，连续追问不用重复背景，问“下一步该做什么”能接上前面的报错诊断。
- **不编造**：画面里没有相关内容时直说，提示词里明确要求它不要从无关画面里硬凑接线结论。
- **知识库**：`apps/embedeye/kb/`，覆盖 C 语言与报错、STM32、FreeRTOS、电路、51 单片机、常用模块、Arduino/ESP32、实验流程；资料来源见 `kb/SOURCES.md`。

**设计取舍**：

- 意图路由用规则而不是模型：快、离线、结果可预测，也方便测试；代价是规则要人工维护，新说法要补关键词。
- 不单独调 OCR——强版视觉模型自己就能读出屏幕上的报错文字，省掉一次 2 秒的调用。
- 语音识别用板上的 SenseVoice 而不是云端——离线可用、不涉及回声问题；代价是需要关闭 AI-ISP（应用会自动关，弱光画质略降）。

## 可复现评测

要回答的是“知识库和串口各带来多少提升”。做法是同一批故障分别用三组输入问：

- **A** 只拍照
- **B** 拍照 + 知识库
- **C** 拍照 + 知识库 + 串口日志

- `testcases/`：12 个固定用例（F01–F10、N01/N02），每个含固定问题、参考根因、合格要点、注入方法；数据和采集步骤都齐了
- `firmware/`：STM32F103C8T6 故障注入固件，`-DFAULT_ID=n` 与用例编号一一对应
- `tools/replay.py`：回放一条提问记录，没板子也能看到同一次诊断的输入和输出
- `tools/eval.py`：跑三组对比、生成断点续跑的调用记录、打乱顺序的盲评表和过程报告
- `docs/`：`wiring.md` 接线（含 NRST 自动复位接法）、`bom.md` 物料、`reproduce.md` 两条复现路线

一条命令跑完（需要先采集照片和串口）：

```bash
python tools/eval.py run
```

三组走的是同一个 `pipeline.diagnose`，和板子上是同一条路径，没有为评测另写提示词。
质量分只能人打，`report.md` 里不含评分。

## 目录

```
apps/
  embedeye/            EmbedEye（部署到 /maixapp/apps/embedeye）
    app.yaml  main.py  icon.png
    embedeye/ee.py       主流程与状态机
    embedeye/router.py   规则路由
    embedeye/kb.py       知识库检索
    embedeye/answer.py   提示词与答案解析
    embedeye/memory.py   会话记忆与笔记
    embedeye/pipeline.py 诊断流程（纯函数，不 import maix，板端/回放/评测共用）
    embedeye/records.py  提问记录（六件套）与提交号
    embedeye/serial_probe.py 目标板串口后台采集（含波特率自动切换）
    embedeye/board_reset.py  目标板 NRST 自动复位（GPIO 脉冲 + 等新 [boot]）
    embedeye/watch.py    主动发现：预览页盯串口，异常自己提示
    embedeye/probe.py    信号探针纯函数：解包、8-N-1 校验、位宽拟合、质量判定
    embedeye/probe_hw.py 探针采集层：真机 SPI2 / 假设备 / 互斥采集 / 校准校验
    kb/*.md              知识库（8 个文件 96 条）+ SOURCES.md
  pineacam_eye/        松果之眼（部署到 /maixapp/apps/pineacam_eye）
shared/pcamp/          两个应用共用的模块（部署时拷进各自目录）
  config.py            配置：默认值 <- /root/pineacam/config.json <- 环境变量
  map_api.py           MAP 客户端：对话/看图 + VoxCPM 流式语音
  asr.py               SenseVoice 封装 + 麦克风 VAD 录音
  audio_out.py         aplay 流式播放 + WAV 分片剥头
  ui.py                自适应界面、触摸按钮
  busy.py              busy 标记（与 OTA 更新器协作）
tools/
  board.py             deploy / run / set-key / set-proxy / status / tunnel
  usbbridge.py         USB 网桥：板子借用电脑网络（无需 Wi-Fi、无需管理员权限）
  hwtest.py            板端硬件自检
  test_kb.py           知识库/路由/解析的本地自测
  replay.py            回放一条提问记录（--offline 校验 / --live 重跑）
  spi_probe.py         信号探针工具：simulate / capture / calibrate / analyze
  probe_synth.py       电脑端样本生成器（只给测试和 simulate 用）
  eval.py              A/B/C 三组对比评测、盲评表、报告
  probe_*.py           模型能力探测脚本（意图分类、视觉与 OCR）
testdata/              测试图片（带编译报错的代码截图）
testcases/             12 个故障用例：case.yaml + 照片/串口
firmware/              STM32F103C8T6 故障注入固件（CubeMX + HAL）
docs/                  接线、物料、复现步骤
  screenshots/         真机界面与波形截图（首页、波形页、200 Hz 波形）
eval/                  tools/eval.py 的输出目录
samples/               示例记录（供没板子的人回放）
tests/                 电脑端测试（tests/fake_maix 是板子外设的桩）
```

## 首次使用

```bash
# 0. USB 连接板子，配一次免密（密码 sipeed）
ssh-copy-id root@10.113.34.1          # 板子 IP：电脑 USB 网卡地址末位改成 1

# 1. 体检
python tools/board.py status

# 2. 板子没连 Wi-Fi 时，借电脑的网络（保持运行）
python tools/board.py tunnel

# 3. 写入 MAP 个人 API Key（platform.modelbest.cn 控制台 → API Keys；只读电脑环境变量，不经过对话）
export MODELBEST_API_KEY=xxx          # PowerShell: $env:MODELBEST_API_KEY="xxx"
python tools/board.py set-key

# 4. 部署，首页会出现两个应用
python tools/board.py deploy
```

## 调试

```bash
python tools/board.py run --app embedeye --seconds 60            # 暂停启动器，直接跑并看日志
python tools/board.py run --app embedeye --ee-auto "这个报错是什么意思|下一步该做什么" \
    --ee-image root/pineacam_dev/error_screen_1280.jpg --seconds 60   # 自动提问 + 固定图片代替拍照
python tools/board.py run --app pineacam_eye --autoshoot 4 --seconds 30
python tools/board.py run --app embedeye --speak 0                # 只出字不出声
```

板上日志：`/tmp/embedeye.log`、`/tmp/pineacam_eye.log`。`--ee-image` 的路径不要以 `/` 开头（Git Bash 会把它转成 Windows 路径）。

## 往 GitHub 推

```bash
python tools/gh_api_push.py        # 需要 gh 已登录；把本地整棵树经 REST API 推到 main
```

本地和远端的提交 SHA 是两套（远端提交是按本地内容重建的），所以不用 `git push`，也不要 `git pull`。
远端如果有本地没有的内容（比如在网页上直接改过文件），工具会停下并提示；确认要覆盖再加 `--force`。

## 配置（板上 `/root/pineacam/config.json`）

| 字段 | 默认 | 说明 |
|---|---|---|
| `api_key` | 空 | MAP 个人 Key；也可用环境变量 `MODELBEST_API_KEY` |
| `proxy` | 空 | 如 `http://127.0.0.1:18080`，配合 `python tools/board.py tunnel` |
| `vision_model` | `MiniCPM-V-4.7-35B-A3B` | 松果之眼看图模型 |
| `ee_model` | `MiniCPM-V-4.7-35B-A3B` | EmbedEye 用的模型 |
| `ee_capture` | `[1280, 720]` | EmbedEye 拍照分辨率（当前用 1280x720） |
| `ee_mic_volume` | 55 | 麦克风增益（100 时外放会削波） |
| `ee_auto_ai_isp` | true | 语音识别需要 NPU，自动关闭 AI-ISP |
| `tts_model` / `tts_voice` | `VoxCPM2` / `default` | 语音合成 |
| `volume` | 80 | 软件音量 0–100 |
| `speak` | true | 是否语音播报 |
| `ee_probe_enabled` | false | 信号探针开关；关闭时不初始化 SPI、不读校准文件 |
| `ee_probe_calibration` | 空 | 探针校准文件；空 = 没有可用校准：只画波形、做接线自检，不报数值 |

## 板端约定（都已遵守）

- 拍完先 `close()` 摄像头再请求模型，重新打开前留 0.3s 让缓冲池释放（否则容易 `AX_POOL` 错误）
- 播放走 `aplay -D plughw:0,1` 子进程：`maix` 的 `Player.play()` 阻塞期间不释放 GIL，会冻住界面
- 使用摄像头/模型期间把 PID 写进 `/maixapp/modelbest/run/busy`，结束后清除并 `boot.py resume`，避免 OTA 在演示中途升级
- 摄像头、麦克风、扬声器同一时间只能被一个程序占用：跑这两个应用时先退出 O5 Harness

## 已知限制

- 界面效果没法远程截图（这块板的显示不走 `/dev/fb0`），但已有真机屏幕照片，见上面「真机截图」；其余以真机目测为准。
- 识别准确率依赖 SenseVoice 对中英混说的处理，专业术语（如 `HAL_GPIO_TogglePin`）可能识别不准；说不上来时用快捷按钮。
- 知识库是人工整理的 96 条，覆盖不到的问题由模型自身知识回答。
- 串口、自动复位、主动发现都假设目标板按 `docs/wiring.md` 接线；接错时表现为“读不到串口”“复位没反应”，
  应用不会提示是线的问题。
- 复现步骤和检查表见 `docs/reproduce.md`。
