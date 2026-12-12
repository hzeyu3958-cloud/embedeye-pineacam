/* STM32F103C8T6 最小系统板 + CubeMX(HAL) 故障注入固件。
 *
 * 用本文件替换 CubeMX 生成的 Core/Src/main.c，并把 Src/faults.c、Src/oled_ssd1306.c 加进工程，
 * Inc/faults.h、Inc/oled_ssd1306.h 放进 Core/Inc。编译时加 -DFAULT_ID=n 切换故障。
 * 具体步骤见 firmware/README.md。
 *
 * 打印原则：只打印普通学生会打印的东西（状态、HAL 返回值、故障寄存器），
 * 不打印根因、不打印 FAULT_ID，照片里也不能出现故障标签。
 *
 * 板级约定（与 docs/wiring.md 一致）：
 *   PC13  板载 LED，低电平点亮（心跳指示，不随故障变）
 *   PB1   外接 LED + 1k 限流电阻，高电平点亮（F02/F10 看它）
 *   PB0   外接按键，另一端接 GND（F04/F05 看它）
 *   PA9   调试串口 TX -> 松果CAM RX（F01 看它）
 *   PB6/PB7  I2C1 -> SSD1306 OLED（F03/F09 看它）
 */
#include "stm32f1xx_hal.h"
#include "faults.h"
#include "oled_ssd1306.h"
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#if FAULT_TASK_STACK_OVERFLOW || FAULT_ISR_QUEUE
#include "FreeRTOS.h"
#include "task.h"
#include "queue.h"
#endif

UART_HandleTypeDef huart1;
I2C_HandleTypeDef hi2c1;

/* 先声明再调用：新版 GCC 把隐式声明当错误（-Werror=implicit-function-declaration） */
void SystemClock_Config(void);
void MX_GPIO_Init(void);
void MX_USART1_UART_Init(void);
void MX_I2C1_Init(void);
void Error_Handler(void);

/* ---------------------------------------------------------------- 打印 */
static void dbg(const char *fmt, ...)
{
    char buf[160];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (n > 0) {
        HAL_UART_Transmit(&huart1, (uint8_t *)buf, (uint16_t)(n < (int)sizeof buf ? n : (int)sizeof buf - 1), 200);
    }
}

/* ---------------------------------------------------------------- 外设 */
static void led_set(int on)
{
    HAL_GPIO_WritePin(GPIOB, GPIO_PIN_1, on ? GPIO_PIN_SET : GPIO_PIN_RESET);      /* 外接 LED */
    HAL_GPIO_WritePin(GPIOC, GPIO_PIN_13, on ? GPIO_PIN_RESET : GPIO_PIN_SET);     /* 板载 LED，低电平点亮 */
}

static int key_level(void)
{
    return HAL_GPIO_ReadPin(GPIOB, GPIO_PIN_0) == GPIO_PIN_SET ? 1 : 0;
}

static void key_scan(void)
{
    static int last = -1;
#if !FAULT_KEY_NO_DEBOUNCE
    static uint32_t last_ms = 0;                   /* F05 不消抖，用不到这个时间戳 */
#endif
    int now = key_level();
#if FAULT_KEY_NO_DEBOUNCE
    if (now != last) {
        last = now;
        dbg("[dbg] key=%d\r\n", now);
    }
#else
    if (now != last) {
        if (HAL_GetTick() - last_ms >= 20) {          /* 20ms 消抖 */
            last = now;
            last_ms = HAL_GetTick();
            dbg("[dbg] key=%d\r\n", now);
        }
    } else {
        last_ms = HAL_GetTick();
    }
#endif
}

static void oled_tick(void)
{
    static uint32_t last = 0;
    static uint8_t pattern = 0;
    if (HAL_GetTick() - last < 2000U) {
        return;
    }
    last = HAL_GetTick();
    pattern = pattern ? 0x00 : 0xFF;
    HAL_StatusTypeDef st = oled_fill(&hi2c1, FAULT_OLED_ADDR, pattern);
    dbg("[dbg] oled fill ret=%d\r\n", (int)st);
}

/* ---------------------------------------------------------------- FreeRTOS 故障 */
#if FAULT_TASK_STACK_OVERFLOW
static void overflow_task(void *arg)
{
    (void)arg;
    for (;;) {
        /* 故意把 24 字的栈用爆：64 字节数组直接在任务栈上。
         * 必须 volatile：-Os/-O2 会把“写了没人读”的数组整个删掉，栈就不溢出了。 */
        volatile char big[64];
        unsigned i;
        for (i = 0; i < sizeof big; i++) {
            big[i] = (char)0x5A;
        }
        (void)big[0];
        vTaskDelay(1);
    }
}

void vApplicationStackOverflowHook(TaskHandle_t task, char *name)
{
    (void)task;
    dbg("[rtos] task overflow: %s\r\n", name ? name : "?");
    while (1) {
    }
}
#endif

#if FAULT_ISR_QUEUE
static QueueHandle_t key_q;

static void queue_task(void *arg)
{
    (void)arg;
    int v = 0;
    for (;;) {
        if (xQueueReceive(key_q, &v, portMAX_DELAY) == pdPASS) {
            dbg("[rtos] queue got %d\r\n", v);
        }
    }
}

void HAL_GPIO_EXTI_Callback(uint16_t pin)
{
    if (pin == GPIO_PIN_0) {
        int v = 1;
        xQueueSend(key_q, &v, 0);            /* 中断里用了非 FromISR 的接口 */
    }
}
#endif

/* ---------------------------------------------------------------- 主程序 */
int main(void)
{
    HAL_Init();
    SystemClock_Config();
    MX_GPIO_Init();
    MX_USART1_UART_Init();
    MX_I2C1_Init();
    fault_set_uart(&huart1);

    char line[96];
    fault_boot_line(line, sizeof line);
    dbg("%s", line);
    dbg("[dbg] i2c1 ok, oled addr=0x%02X\r\n", FAULT_OLED_ADDR);

    HAL_StatusTypeDef oled = oled_init(&hi2c1, FAULT_OLED_ADDR);
    dbg("[dbg] oled init ret=%d\r\n", (int)oled);
    if (oled == HAL_OK) {
        dbg("[dbg] oled fill ret=%d\r\n", (int)oled_fill(&hi2c1, FAULT_OLED_ADDR, 0xFF));
    }

#if FAULT_TASK_STACK_OVERFLOW
    dbg("[rtos] creating task\r\n");
    xTaskCreate(overflow_task, "ovf", 24, NULL, 2, NULL);
    vTaskStartScheduler();
#endif

#if FAULT_ISR_QUEUE
    key_q = xQueueCreate(8, sizeof(int));
    xTaskCreate(queue_task, "key", 128, NULL, 2, NULL);
    dbg("[rtos] queue ready, press key\r\n");
    vTaskStartScheduler();
#endif

    uint32_t beat = HAL_GetTick();
    int on = 0;
    for (;;) {
        if (HAL_GetTick() - beat >= 500U) {
            beat = HAL_GetTick();
            on = !on;
            led_set(on);
            dbg("[dbg] led=%d key=%d\r\n", on, key_level());
        }
        key_scan();
        oled_tick();
#if FAULT_ILLEGAL_ACCESS
        if (HAL_GetTick() > 3000U) {
            fault_illegal_access();
        }
#endif
    }
}

/* ---------------------------------------------------------------- 初始化 */
void SystemClock_Config(void)
{
    RCC_OscInitTypeDef osc = {0};
    RCC_ClkInitTypeDef clk = {0};

    osc.OscillatorType = RCC_OSCILLATORTYPE_HSE;
    osc.HSEState = RCC_HSE_ON;
    osc.HSEPredivValue = RCC_HSE_PREDIV_DIV1;
    osc.PLL.PLLState = RCC_PLL_ON;
    osc.PLL.PLLSource = RCC_PLLSOURCE_HSE;
    osc.PLL.PLLMUL = RCC_PLL_MUL9;                 /* 8MHz * 9 = 72MHz */
    if (HAL_RCC_OscConfig(&osc) != HAL_OK) {
        Error_Handler();
    }

    clk.ClockType = RCC_CLOCKTYPE_HCLK | RCC_CLOCKTYPE_SYSCLK | RCC_CLOCKTYPE_PCLK1 | RCC_CLOCKTYPE_PCLK2;
    clk.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
    clk.AHBCLKDivider = RCC_SYSCLK_DIV1;
    clk.APB1CLKDivider = RCC_HCLK_DIV2;
    clk.APB2CLKDivider = RCC_HCLK_DIV1;
    if (HAL_RCC_ClockConfig(&clk, FLASH_LATENCY_2) != HAL_OK) {
        Error_Handler();
    }
}

void MX_GPIO_Init(void)
{
    GPIO_InitTypeDef gpio = {0};

    __HAL_RCC_GPIOC_CLK_ENABLE();
    __HAL_RCC_GPIOD_CLK_ENABLE();
    __HAL_RCC_GPIOA_CLK_ENABLE();
    /* GPIOB 的时钟这里一律打开：F02 不能靠“跳过这一句”来造，
     * 因为 MX_I2C1_Init 为了 PB6/PB7 一定会再把 GPIOB 时钟打开（CubeMX 生成的就是这样）。 */
    __HAL_RCC_GPIOB_CLK_ENABLE();

    /* PC13 板载 LED（低电平点亮） */
    gpio.Pin = GPIO_PIN_13;
    gpio.Mode = GPIO_MODE_OUTPUT_PP;
    gpio.Pull = GPIO_NOPULL;
    gpio.Speed = GPIO_SPEED_FREQ_LOW;
    HAL_GPIO_Init(GPIOC, &gpio);
    HAL_GPIO_WritePin(GPIOC, GPIO_PIN_13, GPIO_PIN_SET);   /* 先灭 */

    /* PB1 外接 LED：F02 的时候跳过 HAL_GPIO_Init，只写 ODR。
     * 引脚还停在复位后的浮空输入状态，写 ODR 不会驱动任何电平，灯就一直不亮。 */
#if !FAULT_LED_NO_INIT
    gpio.Pin = GPIO_PIN_1;
    HAL_GPIO_Init(GPIOB, &gpio);
#endif
    HAL_GPIO_WritePin(GPIOB, GPIO_PIN_1, GPIO_PIN_RESET);

    /* PB0 外接按键：F04 的时候是浮空输入 */
    gpio.Pin = GPIO_PIN_0;
    gpio.Mode = GPIO_MODE_IT_FALLING;
#if FAULT_KEY_NO_PULLUP
    gpio.Pull = GPIO_NOPULL;
#else
    gpio.Pull = GPIO_PULLUP;
#endif
    HAL_GPIO_Init(GPIOB, &gpio);

    HAL_NVIC_SetPriority(EXTI0_IRQn, 5, 0);
    HAL_NVIC_EnableIRQ(EXTI0_IRQn);
}

void MX_USART1_UART_Init(void)
{
    GPIO_InitTypeDef gpio = {0};

    /* 时钟和引脚（等价于 CubeMX 生成的 HAL_UART_MspInit） */
    __HAL_RCC_USART1_CLK_ENABLE();
    __HAL_RCC_GPIOA_CLK_ENABLE();
    gpio.Pin = GPIO_PIN_9;                         /* PA9  = TX */
    gpio.Mode = GPIO_MODE_AF_PP;
    gpio.Speed = GPIO_SPEED_FREQ_HIGH;
    HAL_GPIO_Init(GPIOA, &gpio);
    gpio.Pin = GPIO_PIN_10;                        /* PA10 = RX */
    gpio.Mode = GPIO_MODE_INPUT;
    gpio.Pull = GPIO_PULLUP;
    HAL_GPIO_Init(GPIOA, &gpio);

    huart1.Instance = USART1;
    huart1.Init.BaudRate = FAULT_UART_BAUD;        /* F01：9600，接收端按 115200 就是乱码 */
    huart1.Init.WordLength = UART_WORDLENGTH_8B;
    huart1.Init.StopBits = UART_STOPBITS_1;
    huart1.Init.Parity = UART_PARITY_NONE;
    huart1.Init.Mode = UART_MODE_TX_RX;
    huart1.Init.HwFlowCtl = UART_HWCONTROL_NONE;
    huart1.Init.OverSampling = UART_OVERSAMPLING_16;
    if (HAL_UART_Init(&huart1) != HAL_OK) {
        Error_Handler();
    }
}

void MX_I2C1_Init(void)
{
    GPIO_InitTypeDef gpio = {0};

    /* CubeMX 生成的 I2C 初始化会自己开 GPIOB 时钟并配置 PB6/PB7。
     * F02（PB1 没配置成输出）就是靠这里说明“关 GPIOB 时钟造不出来”。 */
    __HAL_RCC_GPIOB_CLK_ENABLE();
    gpio.Pin = GPIO_PIN_6 | GPIO_PIN_7;
    gpio.Mode = GPIO_MODE_AF_OD;
    gpio.Speed = GPIO_SPEED_FREQ_HIGH;
    HAL_GPIO_Init(GPIOB, &gpio);
    __HAL_RCC_I2C1_CLK_ENABLE();

    hi2c1.Instance = I2C1;
    hi2c1.Init.ClockSpeed = 100000;
    hi2c1.Init.DutyCycle = I2C_DUTYCYCLE_2;
    hi2c1.Init.OwnAddress1 = 0;
    hi2c1.Init.AddressingMode = I2C_ADDRESSINGMODE_7BIT;
    hi2c1.Init.DualAddressMode = I2C_DUALADDRESS_DISABLE;
    hi2c1.Init.OwnAddress2 = 0;
    hi2c1.Init.GeneralCallMode = I2C_GENERALCALL_DISABLE;
    hi2c1.Init.NoStretchMode = I2C_NOSTRETCH_DISABLE;
    if (HAL_I2C_Init(&hi2c1) != HAL_OK) {
        Error_Handler();
    }
}

void Error_Handler(void)
{
    dbg("[fault] Error_Handler\r\n");
    while (1) {
    }
}

/* ---------------------------------------------------------------- 中断 */
void EXTI0_IRQHandler(void)
{
    HAL_GPIO_EXTI_IRQHandler(GPIO_PIN_0);
}

/* F07/F08 之外的构建不需要 EXT 回调 */
#if !FAULT_ISR_QUEUE
void HAL_GPIO_EXTI_Callback(uint16_t pin)
{
    if (pin == GPIO_PIN_0) {
        dbg("[dbg] exti key\r\n");
    }
}
#endif
