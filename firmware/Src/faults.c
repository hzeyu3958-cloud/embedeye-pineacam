/* 故障注入相关的辅助函数 + HardFault 现场打印。
 *
 * HardFault_Handler 里只打印寄存器（CFSR/HFSR/BFAR），那是学生自己也能读到的东西，
 * 不写“非法地址”这类结论，否则照片一拍就把答案送出去了。
 */
#include "stm32f1xx_hal.h"
#include "faults.h"
#include <stdio.h>
#include <string.h>

static UART_HandleTypeDef *dbg_uart;

void fault_set_uart(UART_HandleTypeDef *uart)
{
    dbg_uart = uart;
}

static void uart_line(const char *s)
{
    if (dbg_uart == NULL) {
        return;
    }
    HAL_UART_Transmit(dbg_uart, (uint8_t *)s, (uint16_t)strlen(s), 200);
}

void fault_boot_line(char *buf, unsigned len)
{
    /* 只说明这是哪块板、什么配置，不出现 FAULT_ID */
    snprintf(buf, len, "[boot] STM32F103C8T6 HAL, SYSCLK=%luHz, UART=%lu\r\n",
             (unsigned long)HAL_RCC_GetSysClockFreq(),
             (unsigned long)(dbg_uart ? dbg_uart->Init.BaudRate : 0UL));
}

void fault_illegal_access(void)
{
    /* 0xFFFFFFF0 在 Cortex-M3 上不是合法地址：取指/访问都会进 HardFault */
    volatile uint32_t *bad = (volatile uint32_t *)0xFFFFFFF0UL;
    *bad = 0xA5A5A5A5UL;
}

void fault_assert(const char *file, int line)
{
    /* FreeRTOS 的 configASSERT 落点：只打文件和行号，串口上能看见“停在哪了” */
    char buf[128];
    snprintf(buf, sizeof buf, "[fatal] assert failed at %s:%d\r\n",
             file ? file : "?", line);
    uart_line(buf);
    __disable_irq();
    while (1) {
        /* 停在现场，方便拍照 */
    }
}

void HardFault_Handler(void)
{
    char line[96];
    uint32_t cfsr = SCB->CFSR;
    uint32_t hfsr = SCB->HFSR;
    uint32_t bfar = SCB->BFAR;
    uart_line("[fault] HardFault\r\n");
    snprintf(line, sizeof line, "[fault] CFSR=0x%08lX HFSR=0x%08lX BFAR=0x%08lX\r\n",
             (unsigned long)cfsr, (unsigned long)hfsr, (unsigned long)bfar);
    uart_line(line);
    while (1) {
        /* 停在现场，方便拍照和接调试器 */
    }
}

int _write(int fd, char *ptr, int len)
{
    (void)fd;
    if (dbg_uart != NULL && len > 0) {
        HAL_UART_Transmit(dbg_uart, (uint8_t *)ptr, (uint16_t)len, 200);
    }
    return len;
}
