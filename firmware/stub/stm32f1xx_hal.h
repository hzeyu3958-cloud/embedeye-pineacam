/* 只给 tools/fw_compile_check.py 用的假 HAL 头。
 *
 * 作用：仓库里没有 STM32F1 的 HAL 包，但“编译得过去吗、-Os 下这个数组还在吗”
 * 这两件事必须真让编译器回答，不能靠肉眼看代码。这个头把 main.c / faults.c /
 * oled_ssd1306.c 用到的类型、宏、函数声明补出来，值随便给（不烧录、不运行），
 * 只求类型对得上、名字对得上。真机上必须换成 CubeMX 生成的真 HAL。
 */
#ifndef STUB_STM32F1XX_HAL_H
#define STUB_STM32F1XX_HAL_H

#include <stdint.h>

typedef enum { HAL_OK = 0, HAL_ERROR = 1, HAL_BUSY = 2, HAL_TIMEOUT = 3 } HAL_StatusTypeDef;
typedef enum { GPIO_PIN_RESET = 0, GPIO_PIN_SET = 1 } GPIO_PinState;

typedef struct { uint32_t dummy; } GPIO_TypeDef;
typedef struct { uint32_t dummy; } USART_TypeDef;
typedef struct { uint32_t dummy; } I2C_TypeDef;

typedef struct {
    uint32_t Pin;
    uint32_t Mode;
    uint32_t Pull;
    uint32_t Speed;
} GPIO_InitTypeDef;

typedef struct {
    uint32_t BaudRate;
    uint32_t WordLength;
    uint32_t StopBits;
    uint32_t Parity;
    uint32_t Mode;
    uint32_t HwFlowCtl;
    uint32_t OverSampling;
} UART_InitTypeDef;

typedef struct {
    USART_TypeDef *Instance;
    UART_InitTypeDef Init;
} UART_HandleTypeDef;

typedef struct {
    uint32_t ClockSpeed;
    uint32_t DutyCycle;
    uint32_t OwnAddress1;
    uint32_t AddressingMode;
    uint32_t DualAddressMode;
    uint32_t OwnAddress2;
    uint32_t GeneralCallMode;
    uint32_t NoStretchMode;
} I2C_InitTypeDef;

typedef struct {
    I2C_TypeDef *Instance;
    I2C_InitTypeDef Init;
} I2C_HandleTypeDef;

typedef struct {
    uint32_t PLLState;
    uint32_t PLLSource;
    uint32_t PLLMUL;
} RCC_PLLInitTypeDef;

typedef struct {
    uint32_t OscillatorType;
    uint32_t HSEState;
    uint32_t HSEPredivValue;
    RCC_PLLInitTypeDef PLL;
} RCC_OscInitTypeDef;

typedef struct {
    uint32_t ClockType;
    uint32_t SYSCLKSource;
    uint32_t AHBCLKDivider;
    uint32_t APB1CLKDivider;
    uint32_t APB2CLKDivider;
} RCC_ClkInitTypeDef;

typedef struct {
    volatile uint32_t CFSR;
    volatile uint32_t HFSR;
    volatile uint32_t BFAR;
} SCB_Type;

/* 引脚编号 */
#define GPIO_PIN_0   ((uint32_t)0x0001)
#define GPIO_PIN_1   ((uint32_t)0x0002)
#define GPIO_PIN_6   ((uint32_t)0x0040)
#define GPIO_PIN_7   ((uint32_t)0x0080)
#define GPIO_PIN_9   ((uint32_t)0x0200)
#define GPIO_PIN_10  ((uint32_t)0x0400)
#define GPIO_PIN_13  ((uint32_t)0x2000)

/* 模式 */
#define GPIO_MODE_INPUT       0x00000000U
#define GPIO_MODE_OUTPUT_PP   0x00000001U
#define GPIO_MODE_AF_PP       0x00000002U
#define GPIO_MODE_AF_OD       0x00000003U
#define GPIO_MODE_IT_FALLING  0x00000004U
#define GPIO_NOPULL           0x00000000U
#define GPIO_PULLUP           0x00000001U
#define GPIO_SPEED_FREQ_LOW   0x00000002U
#define GPIO_SPEED_FREQ_HIGH  0x00000003U

/* UART */
#define UART_WORDLENGTH_8B    0x0000U
#define UART_STOPBITS_1       0x0000U
#define UART_PARITY_NONE      0x0000U
#define UART_MODE_TX_RX       0x000CU
#define UART_HWCONTROL_NONE   0x0000U
#define UART_OVERSAMPLING_16  0x0000U

/* I2C */
#define I2C_DUTYCYCLE_2          0x00000000U
#define I2C_ADDRESSINGMODE_7BIT  0x00004000U
#define I2C_DUALADDRESS_DISABLE  0x00000000U
#define I2C_GENERALCALL_DISABLE  0x00000000U
#define I2C_NOSTRETCH_DISABLE    0x00000000U

/* RCC */
#define RCC_OSCILLATORTYPE_HSE  0x00000001U
#define RCC_HSE_ON              0x00010000U
#define RCC_HSE_PREDIV_DIV1     0x00000000U
#define RCC_PLL_ON              0x00000002U
#define RCC_PLLSOURCE_HSE       0x00010000U
#define RCC_PLL_MUL9            0x00180000U
#define RCC_CLOCKTYPE_HCLK      0x00000001U
#define RCC_CLOCKTYPE_SYSCLK    0x00000002U
#define RCC_CLOCKTYPE_PCLK1     0x00000004U
#define RCC_CLOCKTYPE_PCLK2     0x00000008U
#define RCC_SYSCLKSOURCE_PLLCLK 0x00000002U
#define RCC_SYSCLK_DIV1         0x00000000U
#define RCC_HCLK_DIV2           0x00000400U
#define RCC_HCLK_DIV1           0x00000000U
#define FLASH_LATENCY_2         0x00000002U

/* 中断号 */
#define EXTI0_IRQn              6

/* 实例与寄存器块（假地址，只为过编译） */
#define GPIOA   ((GPIO_TypeDef *)0x40010800UL)
#define GPIOB   ((GPIO_TypeDef *)0x40010C00UL)
#define GPIOC   ((GPIO_TypeDef *)0x40011000UL)
#define GPIOD   ((GPIO_TypeDef *)0x40011400UL)
#define USART1  ((USART_TypeDef *)0x40013800UL)
#define I2C1    ((I2C_TypeDef *)0x40005400UL)
#define SCB     ((SCB_Type *)0xE000ED00UL)

#define __HAL_RCC_GPIOA_CLK_ENABLE()   ((void)0)
#define __HAL_RCC_GPIOB_CLK_ENABLE()   ((void)0)
#define __HAL_RCC_GPIOC_CLK_ENABLE()   ((void)0)
#define __HAL_RCC_GPIOD_CLK_ENABLE()   ((void)0)
#define __HAL_RCC_USART1_CLK_ENABLE()  ((void)0)
#define __HAL_RCC_I2C1_CLK_ENABLE()    ((void)0)

void __disable_irq(void);

void HAL_Init(void);
HAL_StatusTypeDef HAL_RCC_OscConfig(RCC_OscInitTypeDef *osc);
HAL_StatusTypeDef HAL_RCC_ClockConfig(RCC_ClkInitTypeDef *clk, uint32_t latency);
uint32_t HAL_RCC_GetSysClockFreq(void);
uint32_t HAL_GetTick(void);
void HAL_GPIO_Init(GPIO_TypeDef *port, GPIO_InitTypeDef *init);
void HAL_GPIO_WritePin(GPIO_TypeDef *port, uint16_t pin, GPIO_PinState state);
GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *port, uint16_t pin);
void HAL_GPIO_EXTI_IRQHandler(uint16_t pin);
void HAL_NVIC_SetPriority(int32_t irqn, uint32_t preempt, uint32_t sub);
void HAL_NVIC_EnableIRQ(int32_t irqn);
HAL_StatusTypeDef HAL_UART_Init(UART_HandleTypeDef *uart);
HAL_StatusTypeDef HAL_UART_Transmit(UART_HandleTypeDef *uart, uint8_t *data, uint16_t len,
                                    uint32_t timeout);
HAL_StatusTypeDef HAL_I2C_Init(I2C_HandleTypeDef *i2c);
HAL_StatusTypeDef HAL_I2C_Master_Transmit(I2C_HandleTypeDef *i2c, uint16_t addr, uint8_t *data,
                                          uint16_t len, uint32_t timeout);

#endif /* STUB_STM32F1XX_HAL_H */
