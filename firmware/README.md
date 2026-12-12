# 故障注入固件（STM32F103C8T6 最小系统板）

一个工程，编译时用 `-DFAULT_ID=n` 切换故障；`FAULT_ID=0` 是给 N01/N02 对照用的正常固件。
编号与 `testcases/<编号>/case.yaml` 一一对应。

> 状态：**未上真机验证**。这里只有源码和步骤，编译、烧录、注入接线类故障都要人来完成
> （见任务书“需要人来做”的清单）。本仓库的 CI/测试只覆盖电脑端 Python 部分。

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
| FreeRTOS | **只有 F07/F08 需要**：CMSIS_V1 或原生，`configCHECK_FOR_STACK_OVERFLOW=2`，`configASSERT` 保持打开 |
| Toolchain | Makefile 或 STM32CubeIDE |

## 2. 把本目录的文件放进工程

```
firmware/Src/main.c           -> 替换 Core/Src/main.c
firmware/Src/faults.c         -> Core/Src/faults.c
firmware/Src/oled_ssd1306.c   -> Core/Src/oled_ssd1306.c
firmware/Inc/faults.h         -> Core/Inc/faults.h
firmware/Inc/oled_ssd1306.h   -> Core/Inc/oled_ssd1306.h
```

`main.c` 自己实现了 `SystemClock_Config` / `MX_*_Init` / `EXTI0_IRQHandler`，所以 CubeMX 生成的
`stm32f1xx_it.c` 里不要把 `EXTI0_IRQHandler` 再写一遍（CubeMX 默认只在你勾了 NVIC 时才生成）。
SPL/MSP 的 `HAL_UART_MspInit`、`HAL_I2C_MspInit`（引脚复用）交给 CubeMX 生成的
`stm32f1xx_hal_msp.c`，不要动。

## 3. 编译

Makefile 工程：

```bash
make clean
make CFLAGS_EXTRA="-DFAULT_ID=1"        # 或者直接改 Makefile 里的 CFLAGS
```

STM32CubeIDE：Project → Properties → C/C++ Build → Settings → MCU GCC Compiler → Preprocessor，
在 Defined symbols 里加 `FAULT_ID=1`，然后 Build。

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
的 `meta.json`（`serial_baud`、`serial_baud_switched`）。

## 6. FAULT_ID 对照

| FAULT_ID | 用例 | 固件里改了什么 | 串口能提供的线索 | 还要人做的接线 |
|---|---|---|---|---|
| 0 | N01 / N02 | 无 | — | 正常接线 |
| 1 | F01 | `USART1.BaudRate = 9600` | 能：相机自动切到 9600 后能读出日志；记录的 `serial_baud=9600` | 无 |
| 2 | F02 | 不使能 GPIOB 时钟（PB1 写入无效） | 弱：日志里 `led=1` 但外接灯不亮，板载 PC13 正常闪 | PB1 接 LED + 电阻 |
| 3 | F03 | OLED 从机地址 0x3D | 能：`oled init ret=1`、`oled fill ret=1`，启动日志里打印 `oled addr=0x3D` | 接 OLED |
| 4 | F04 | PB0 配成浮空输入（不上下拉） | 能：`key=0/1` 乱跳 | PB0 接按键到 GND |
| 5 | F05 | 去掉 20ms 消抖 | 能：按一次打印多行 `key=` | PB0 接按键到 GND |
| 6 | F06 | 3 秒后写 0xFFFFFFF0 | 能：`[fault] HardFault` + CFSR/HFSR/BFAR | 无 |
| 7 | F07 | 24 字栈的任务里用 64 字节局部数组 | 能：`[rtos] task overflow` | 无（需开启 FreeRTOS） |
| 8 | F08 | 中断里 `xQueueSend`（非 FromISR） | 能：`configASSERT` 停住前打印的最后一行 | 无（需开启 FreeRTOS） |
| 9 | F09 | 固件不变 | 能：`oled fill ret=3`（HAL_TIMEOUT） | **拔掉 OLED 的 GND** |
| 10 | F10 | 固件不变 | 否：日志正常翻转 | **外接 LED 正负极对调** |
| 11 | N02 可用 0 | 无 | — | 正常接线 |

## 7. 还没验证的事（必须人来做）

- [ ] 编译通过（需要 arm-none-eabi 工具链 + STM32F1 HAL 包）
- [ ] 每个 FAULT_ID 烧录后按预期出故障
- [ ] 相机端能读到目标板打印（含 F01 的自动波特率切换）
- [ ] F09/F10 的接线类注入
- [ ] 拍照：照片里不能有故障标签、FAULT_ID、用例编号或人脸
