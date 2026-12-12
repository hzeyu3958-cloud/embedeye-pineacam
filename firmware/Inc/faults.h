/* 故障注入开关：一个工程，编译时用 -DFAULT_ID=n 切换。
 *
 * 0 = 无故障对照（N01/N02 用它）；编号与 testcases/<编号>/case.yaml 一一对应。
 * 固件只打印状态、HAL 返回值和故障寄存器，绝不直接打印根因，避免答案泄漏。
 */
#ifndef FAULTS_H
#define FAULTS_H

#include "stm32f1xx_hal.h"

#ifndef FAULT_ID
#define FAULT_ID 0
#endif

/* F01 调试串口被改成 9600（相机按 115200 接收） */
#define FAULT_UART_BAUD        (FAULT_ID == 1 ? 9600 : 115200)
/* F02 PB1 没有配置成输出（只写了 ODR，引脚还是浮空输入）
 * 注意：不能靠关 GPIOB 时钟造这个故障——CubeMX 生成的 I2C 初始化会为了 PB6/PB7 再打开它 */
#define FAULT_LED_NO_INIT      (FAULT_ID == 2)
/* F03 OLED 的 I2C 从机地址写错（0x3D 而不是 0x3C） */
#define FAULT_OLED_ADDR         (FAULT_ID == 3 ? 0x3D : 0x3C)
/* F04 按键引脚配成浮空输入（没上拉） */
#define FAULT_KEY_NO_PULLUP    (FAULT_ID == 4)
/* F05 按键没有消抖 */
#define FAULT_KEY_NO_DEBOUNCE  (FAULT_ID == 5)
/* F06 访问非法地址进 HardFault */
#define FAULT_ILLEGAL_ACCESS   (FAULT_ID == 6)
/* F07 FreeRTOS 任务栈溢出（需要 CubeMX 里启用 FreeRTOS） */
#define FAULT_TASK_STACK_OVERFLOW (FAULT_ID == 7)
/* F08 中断里调用非 FromISR 的队列接口（需要 FreeRTOS） */
#define FAULT_ISR_QUEUE        (FAULT_ID == 8)
/* F09 固件无法注入：拔掉 OLED 的 GND 线（I2C 会超时） */
#define FAULT_OLED_NO_GND      (FAULT_ID == 9)
/* F10 外接 LED 极性接反（固件照常翻转，灯就是不亮） */
#define FAULT_LED_REVERSED     (FAULT_ID == 10)

/* 起板时打印一行标识（不含故障编号和根因） */
void fault_set_uart(UART_HandleTypeDef *uart);
void fault_boot_line(char *buf, unsigned len);

/* 访问非法地址，进 HardFault（F06） */
void fault_illegal_access(void);

/* configASSERT 的落点（F08）：打印文件和行号再停住。
 * 用法见 freertos_assert.h 和 firmware/README.md 第 1 节。 */
void fault_assert(const char *file, int line);

#endif /* FAULTS_H */
