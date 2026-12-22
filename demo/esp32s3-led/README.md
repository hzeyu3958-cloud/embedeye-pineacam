# ESP32-S3 点灯演示（两段式）

用松果 CAM 上的 EmbedEye 诊断一块 ESP32-S3：先让代码编译不过，再让代码编译过了但灯不亮。
每一段都由 EmbedEye 看出问题、给出改法，改完当场验证，全程拍照录屏留证。

演示从 `src/main.cpp` 开始（它等于 `steps/01-broken.cpp`）。`steps/` 里三份快照是给你对照和回滚用的，
PlatformIO 只编 `src/`，不会把 `steps/` 编进去。

| 快照 | 状态 | 缺什么 |
|---|---|---|
| `steps/01-broken.cpp` | 编译不过 | `LED_PIN` 没定义 |
| `steps/02-compiles.cpp` | 编译过、灯不亮 | 补了 `#define LED_PIN 4`，但没有 `pinMode` |
| `steps/03-working.cpp` | 灯 500ms 闪一次 | — |

## 1. 接线

| 信号 | ESP32-S3 | 松果 CAM | 说明 |
|---|---|---|---|
| 目标板 TX → 相机 RX | `TX`（GPIO43，U0TXD） | `A22`（UART4_RX） | 单向只接这一根。A22 在板子底部 6 针 1.25mm 小座，不在 2.54 排针上 |
| 地 | `GND` | `GND` | 必须共地，否则全是乱码 |
| 外接 LED | `GPIO4` | — | `GPIO4 → 1kΩ → LED 长脚 → LED 短脚 → GND`（高电平点亮） |

- ESP32 自己供电：USB-TTL 切到 **3.3V**。不要从相机排针取电。
- USB-TTL 的 TX/RX 接 ESP32 的 RX/TX，电脑上开串口监视器看日志；相机只是**并联读 TX 这一根**，
  两个接收端互不影响。
- 相机那侧不用改：`/dev/ttyS4`、115200、`A21/A22`。
- 自动复位不接，换阶段时手按 ESP32 的 `EN` 键。

## 2. 板端先关掉自动波特率

ESP32-S3 上电头几十毫秒固定按 74880 打启动信息，相机按 115200 读会是一小段乱码。
`ee_serial_auto_baud` 开着时相机会自己换速率，把后面正常的日志也读乱。

板上 `/root/pineacam/config.json` 加一行：

```json
{ "ee_serial_auto_baud": false }
```

或者启动时给环境变量 `PINEACAM_EE_SERIAL_AUTO_BAUD=0`。

## 3. 第一段：编译报错

1. 用 VS Code 打开 `demo/esp32s3-led`，终端里跑：

   ```bash
   pio run
   ```

   输出里会出现 `error: 'LED_PIN' was not declared in this scope`。

2. 把**报错那一屏**留好：终端字号调到最大（`Ctrl` + 滚轮），只留关键几行，深色背景高对比，
   别让屏幕反光。
3. 松果 CAM 镜头对准电脑屏幕，点「报错分析」（或说“这个报错是什么意思”）。
4. 期望它读出报错文字，结论是 `LED_PIN` 没有定义，步骤是加一行 `#define LED_PIN 4`。
5. 照它说的改：在 `#include <Arduino.h>` 下面加 `#define LED_PIN 4`，然后

   ```bash
   pio run -t upload
   ```

   编译过了、烧进去了，但 **LED 不亮**。按一下 `EN` 让它重新打 `[boot]`。

这一段考的是**读屏幕**：镜头拍的是显示器，不是板子。如果模型读不出字（字太小、反光），
可以口头把报错念出来再问——但那样就没证明读屏能力，视频里要如实标注，别当成读屏成功。

## 4. 第二段：编译过了但灯不亮

1. 镜头转回板子，让外接 LED 和 GPIO4 那根线都在画面里。
2. 点「接线检查」（或问“LED 为什么不亮”）。
3. 这时两路输入是**互相矛盾**的：串口里 `[boot] ... led_pin=4`，`led=1` 和 `led=0` 一直在翻转，
   但照片里灯是灭的。期望它指出这个矛盾，结论是引脚没配成输出模式。
4. 照它说的改：`setup()` 里 `Serial.begin(115200);` 后面加一行 `pinMode(LED_PIN, OUTPUT);`，
   再 `pio run -t upload`。
5. LED 开始每 500ms 闪一次，串口 `led=1` / `led=0` 和灯的状态对上了。

改成 `steps/03-working.cpp` 那样就对了。

## 5. 留证

每次提问后，板子都会存一条记录（六件套：问题、照片、串口、消息、原始回复、解析后的答案）。

```bash
ssh root@10.113.34.1 "ls -t /maixapp/apps/embedeye/data/records | head -5"
scp -r root@10.113.34.1:/maixapp/apps/embedeye/data/records/<时间戳>_board demo/esp32s3-led/evidence/
```

除记录外，建议另外拍三样：改代码前的报错屏、改完后的代码屏、LED 亮起来的板子。
点「笔记」按钮还能让它把这几轮问答整理成一份学习笔记，一并存下来。

## 6. 演砸了怎么回滚

```bash
cp steps/01-broken.cpp src/main.cpp     # 回到第一段开头，重来
```

- 烧录报 `Failed to connect`：按住 `BOOT`、点一下 `EN` 再松开，然后重烧；或者串口监视器占着 COM 口，关掉再烧。
- 改完代码，编译报的却还是**上一版的错**（比如明明加了 `#define LED_PIN 4`，还报 `LED_PIN` 未定义）：
  增量编译偶尔会用旧内容，先 `pio run -t clean` 再 `pio run`。我在本机实测时遇到过一次。
- 串口监视器里只有开头几行乱码：正常，那是 74880 的启动信息。
- 相机一个字节都读不到：先查 TX→A22 和共地，别急着怀疑代码。

## 7. 上传

待定：论坛（`forum.d-robotics.cc`）、GitHub（`python tools/gh_api_push.py`）还是只作申报表附件。
