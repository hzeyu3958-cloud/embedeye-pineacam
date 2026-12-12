/* 见 oled_ssd1306.h：只做初始化和整屏填充。 */
#include "oled_ssd1306.h"
#include <string.h>

static const uint8_t INIT_CMDS[] = {
    0xAE,             /* display off */
    0xD5, 0x80,       /* clock divide */
    0xA8, 0x3F,       /* multiplex 64 */
    0xD3, 0x00,       /* display offset */
    0x40,             /* start line 0 */
    0x8D, 0x14,       /* charge pump on */
    0x20, 0x00,       /* horizontal addressing */
    0xA1,             /* segment remap */
    0xC8,             /* COM scan dec */
    0xDA, 0x12,       /* COM pins */
    0x81, 0xCF,       /* contrast */
    0xD9, 0xF1,       /* precharge */
    0xDB, 0x40,       /* VCOMH */
    0xA4,             /* display from RAM */
    0xA6,             /* normal (not inverted) */
    0xAF,             /* display on */
};

static HAL_StatusTypeDef send(I2C_HandleTypeDef *i2c, uint8_t addr, uint8_t control,
                              const uint8_t *data, uint16_t len, uint32_t timeout)
{
    /* SSD1306 的每个包：控制字节 0x00=命令，0x40=数据。分块发，避免超长单次传输 */
    uint8_t buf[17];
    while (len > 0) {
        uint16_t n = (len > 16) ? 16 : len;
        buf[0] = control;
        memcpy(&buf[1], data, n);
        HAL_StatusTypeDef st = HAL_I2C_Master_Transmit(i2c, (uint16_t)(addr << 1), buf,
                                                       (uint16_t)(n + 1), timeout);
        if (st != HAL_OK) {
            return st;
        }
        data += n;
        len -= n;
    }
    return HAL_OK;
}

HAL_StatusTypeDef oled_init(I2C_HandleTypeDef *i2c, uint8_t addr)
{
    return send(i2c, addr, 0x00, INIT_CMDS, sizeof INIT_CMDS, 50);
}

HAL_StatusTypeDef oled_fill(I2C_HandleTypeDef *i2c, uint8_t addr, uint8_t pattern)
{
    uint8_t page[16];
    memset(page, pattern, sizeof page);
    for (uint8_t p = 0; p < 8; p++) {
        uint8_t cmd[3] = { (uint8_t)(0xB0 | p), 0x00, 0x10 };      /* page / 列低4位 / 高4位 */
        HAL_StatusTypeDef st = send(i2c, addr, 0x00, cmd, sizeof cmd, 50);
        if (st != HAL_OK) {
            return st;
        }
        for (uint8_t col = 0; col < 8; col++) {                    /* 8 * 16 = 128 列 */
            st = send(i2c, addr, 0x40, page, sizeof page, 50);
            if (st != HAL_OK) {
                return st;
            }
        }
    }
    return HAL_OK;
}
