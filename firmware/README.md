# 故障注入固件（STM32F103C8T6 最小系统板）

一个工程，编译时用 `-DFAULT_ID=n` 切换故障；`FAULT_ID=0` 是给 N01/N02 对照用的正常固件。
编号与 `testcases/<编号>/case.yaml` 一一对应。

> 状态：**没上过真机**。源码、步骤和一份离线编译检查（`tools/fw_compile_check.py`）在这里，
> 编译之外的烧录、跑起来、接线类故障都要人来完成（清单见 `docs/reproduce.md` 末尾
> 「现在还缺的（必须人来做）」）。
> 本仓库的 CI/测试只覆盖电脑端 Python 部分和上面那一项编译检查。

## 1. CubeMX 配置（新建工程时照这个填）

| 项目 | 设置 |
|---|---|
| MCU | STM32F103C8Tx |
| RCC | HSE = Crystal/Ceramic Resonator（板上有 8MHz 晶振；没有晶振就改用 HSI 并把 PLL 换成 ×2/… 保证 64–72MHz） |
| SYS → Debug | Serial Wire（PA13/PA14，留给 ST-Link） |
| USART1 | Asynchronous，115200 8-N-1，PA9=TX、PA10=RX |
| I2C1 | Standard Mode 100kHz，PB6=SCL、PB7=SDA |
| PC13 | GPIO_Output（板载 LED，**低电平点亮**） |
| PB1 | GPIO_Output（外接 LED + 1k 限流电阻） |
| PB0 | GPIO_EXTI0，Falling edge，**Pull-up**（F04 时改由固件注入） |
| FreeRTOS | **只有 F07/F08 需要**：CMSIS_V1 或原生，`configCHECK_FOR_STACK_OVERFLOW=2`，`configASSERT` 保持打开（F08 还要按第 2 节改 `configASSERT`，否则断言只静默死循环） |
| Optimization | **-Os 或 -O2**（F07 的栈溢出必须在这种优化等级下也成立，`tools/fw_compile_check.py` 就是按 -Os 核对的） |
| Toolchain | Makefile 或 STM32CubeIDE |

## 2. 把本目录的文件放进工程

```
firmware/Src/main.c           -> 替换 Core/Src/main.c
firmware/Src/faults.c         -> Core/Src/faults.c
firmware/Src/oled_ssd1306.c   -> Core/Src/oled_ssd1306.c
firmware/Inc/faults.h         -> Core/Inc/faults.h
firmware/Inc/oled_ssd1306.h   -> Core/Inc/oled_ssd1306.h
firmware/Inc/freertos_assert.h -> Core/Inc/freertos_assert.h（只有 F08 用到，但一起放进去无害）
```

**`firmware/stub/` 不要拷进工程**。那是给 `tools/fw_compile_check.py` 用的假 HAL/FreeRTOS 头，
只为在没有 HAL 包的机器上把 `main.c` 编一遍；真机工程必须用 CubeMX 生成的真头文件。

F08 的 `configASSERT`：CubeMX 生成的 `FreeRTOSConfig.h` 默认是
`#define configASSERT(x) if ((x) == 0) { taskDISABLE_INTERRUPTS(); for(;;); }`，
断言一触发只是静默死循环，串口一行都不出。要在 `Core/Inc/FreeRTOSConfig.h` 里改成会打印的版本：

```c
#include "freertos_assert.h"
#undef  configASSERT
#define configASSERT( x ) do { if ((x) == 0) { fault_assert(__FILE__, __LINE__); } } while (0)
```

这样 F08 才会在串口打出 `[fatal] assert failed at queue.c:xxxx`，然后停住等拍照。

`main.c` 自己实现了 `SystemClock_Config` / `MX_*_Init` / `EXTI0_IRQHandler`，所以 CubeMX 生成的
`stm32f1xx_it.c` 里不要把 `EXTI0_IRQHandler` 再写一遍（CubeMX 默认只在你勾了 NVIC 时才生成）。
USART1 和 I2C1 的时钟、PA9/PA10、PB6/PB7 的引脚配置也写在 `MX_*_Init` 里了，所以
`stm32f1xx_hal_msp.c` 里的 `HAL_UART_MspInit` / `HAL_I2C_MspInit` 留空即可，重复配置不冲突。

## 3. 编译

### 3.1 不装 HAL 也能先编一遍（在电脑上跑）

```bash
python tools/fw_compile_check.py            # 0..11 每个 FAULT_ID 都编，缺省 -Os
python tools/fw_compile_check.py --ids 0 7 --keep
```

它用 `firmware/stub/` 里的假头文件，对每个 `FAULT_ID` 把 `main.c` / `faults.c` / `oled_ssd1306.c`
按 `-mcpu=cortex-m3 -mthumb -Os -Wall -Wextra -Werror` 编一遍，另外还做两件核对：

- 从 `overflow_task` 的汇编里读出栈帧大小和写栈指令，确认 `-Os` 下 64 字节数组没被优化掉（F07）；
- 把 `volatile` 去掉做一次反证编译，确认这个检查真的抓得住优化问题（否则检查等于没有）。

已经用 arm-none-eabi-gcc 12.2 跑过：12 个 `FAULT_ID` 全部编过、零警告。
这一步只证明语法和优化行为，**不代表链接过、更不代表烧进去能跑**。

### 3.2 真 HAL 工程

**先改 Makefile 两处，只改一次**。CubeMX 生成的 Makefile 不认识 `CFLAGS_EXTRA`，命令行传进去
不会报错、会被直接丢掉，`FAULT_ID` 一直是 0——烧进去的就是正常固件，故障全都不出现：

```make
# 放在 CFLAGS = ... 那几行之后（CubeMX 写在 Debug/Release 块里），否则会被覆盖
CFLAGS += $(CFLAGS_EXTRA)

# 两个新增的源文件 CubeMX 不知道，得自己加进源文件列表
C_SOURCES += Core/Src/faults.c \
             Core/Src/oled_ssd1306.c
```

改完以后：

```bash
make clean                              # 换 FAULT_ID 必须 clean：make 只看时间戳，否则沿用上一个 .o
make CFLAGS_EXTRA="-DFAULT_ID=1"
st-flash write build/<工程名>.bin 0x08000000
```

`make` 输出里每个 `.c` 的编译行都要带 `-DFAULT_ID=1`，看不到就是上面那行没加对。
`tools/fw_compile_check.py`（3.1）只用假头文件，不产出可烧录的 bin。
用 CubeMX 重新生成代码会覆盖这些手工改动，生成后要再补一次。

STM32CubeIDE：Project → Properties → C/C++ Build → Settings → MCU GCC Compiler → Preprocessor，
在 Defined symbols 里加 `FAULT_ID=1`，然后 Build（源文件同样要加进工程）。

产物：`build/<工程名>.bin`（Makefile）或 `Debug/<工程名>.elf`（CubeIDE）。

## 4. 烧录

```bash
# ST-Link + st-flash
st-flash write build/firmware.bin 0x08000000

# 或 OpenOCD
openocd -f interface/stlink.cfg -f target/stm32f1x.cfg \
        -c "program build/firmware.elf verify reset exit"
```

板子上 `NRST`（丝印 R）留给以后自动复位用，接线见 `docs/wiring.md`。

## 5. 串口

目标板 `PA9 (TX)` → 松果CAM 串口 RX，**两边共地**，3.3V 电平，禁止接 5V 信号。

相机端默认 `/dev/ttyS4`、115200，可用配置改：

```json
{ "ee_serial": true, "ee_serial_device": "/dev/ttyS4",
  "ee_serial_baud": 115200, "ee_serial_pins": [["A21","UART4_TX"],["A22","UART4_RX"]] }
```

波特率不对时相机端会自动依次试 9600/19200/38400/57600/115200，并把实际速率写进记录
的 `meta.json`（`serial_baud`、`serial_baud_switched`）。运行中收到乱码也会重新判一次速率
（攒够 256 字节、质量差、距上次至少 3 秒）。

**评测采集必须关掉自动切速率**，否则 F01 的故障会被悄悄修好、C 组拿到正常文字：

```json
{ "ee_serial_auto_baud": false }
```

环境变量 `PINEACAM_EE_SERIAL_AUTO_BAUD=0` 等价。采集就用 `tools/capture_serial.py`
（按固定速率原样读，不做任何猜测），见 `testcases/README.md`。

## 6. FAULT_ID 对照

| FAULT_ID | 用例 | 固件里改了什么 | 串口能提供的线索 | 还要人做的接线 |
|---|---|---|---|---|
| 0 | N01 / N02 | 无 | — | 正常接线 |
| 1 | F01 | `USART1.BaudRate = 9600` | 能：相机自动切到 9600 后能读出日志；记录的 `serial_baud=9600` | 无 |
| 2 | F02 | `MX_GPIO_Init` 里跳过 PB1 的 `HAL_GPIO_Init`，只写 ODR（引脚仍是浮空输入） | 弱：日志里 `led=1` 但外接灯不亮，板载 PC13 正常闪 | PB1 接 LED + 电阻 |
| 3 | F03 | OLED 从机地址写 0x3D（模块实际是 0x3C） | 能：`oled init ret=1`、`oled fill ret=1`，启动日志里打印 `oled addr=0x3D` | 接 **0x3C** 的 OLED（接 0x3D 模块地址正好吻合，屏幕正常亮，故障不出现） |
| 4 | F04 | PB0 配成浮空输入（不上下拉） | 能：`key=0/1` 乱跳 | PB0 接按键到 GND |
| 5 | F05 | 去掉 20ms 消抖（打印格式与正常板完全一致，都是 `key=0/1`） | 能：按一次打印多行 `[dbg] key=` | PB0 接按键到 GND |
| 6 | F06 | 3 秒后写 0xFFFFFFF0 | 能：`[fault] HardFault` + CFSR/HFSR/BFAR | 无 |
| 7 | F07 | 24 字栈的任务里用 `volatile char big[64]` 并逐字节填充（去掉 volatile 会被 -Os 整段删掉） | 能：`[rtos] task overflow` | 无（需开启 FreeRTOS） |
| 8 | F08 | 中断里 `xQueueSend`（非 FromISR）；需按第 2 节改 `configASSERT` | 能：`[fatal] assert failed at queue.c:xxxx`（不改 configASSERT 就只有静默死循环，串口无输出） | 无（需开启 FreeRTOS） |
| 9 | F09 | 固件不变 | 能：`oled fill ret=3`（HAL_TIMEOUT） | **拔掉 OLED 的 GND** |
| 10 | F10 | 固件不变 | 否：日志正常翻转 | **外接 LED 正负极对调** |
| 11 | —（空号） | 无，行为等同 `FAULT_ID=0` | 否：正常日志 | 正常接线 |

## 7. 还没验证的事（必须人来做）

- [x] 编译：`tools/fw_compile_check.py`（stub HAL）下 0..11 全部编过、零警告、F07 的数组在 -Os 下还在
- [ ] Makefile 已加 `CFLAGS += $(CFLAGS_EXTRA)` 和两个源文件，`make` 输出里每个 `.c` 都带 `-DFAULT_ID=n`
- [ ] 接真 HAL 包 + FreeRTOS 后**链接**通过（stub 只到 `-c`，没链接、没跑）
- [ ] 每个 FAULT_ID 烧录后按预期出故障
- [ ] 相机端能读到目标板打印（含 F01 的自动波特率切换）
- [ ] F08 按第 2 节改完 `configASSERT` 后，串口真的出现 `[fatal] assert failed`
- [ ] F09/F10 的接线类注入
- [ ] 拍照：照片里不能有故障标签、FAULT_ID、用例编号或人脸
