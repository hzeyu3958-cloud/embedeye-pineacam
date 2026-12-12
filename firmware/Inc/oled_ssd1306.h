/* 最小 SSD1306 驱动（I2C1, PB6=SCL, PB7=SDA）。
 *
 * 故意只做“初始化 + 全屏点亮/熄灭”，不做字符显示：这样驱动不到 100 行、不用带字库，
 * 故障用例（地址写错、没接地）靠 HAL 返回值和屏幕亮暗就能看出来。
 */
#ifndef OLED_SSD1306_H
#define OLED_SSD1306_H

#include "stm32f1xx_hal.h"

HAL_StatusTypeDef oled_init(I2C_HandleTypeDef *i2c, uint8_t addr);
HAL_StatusTypeDef oled_fill(I2C_HandleTypeDef *i2c, uint8_t addr, uint8_t pattern);

#endif /* OLED_SSD1306_H */
