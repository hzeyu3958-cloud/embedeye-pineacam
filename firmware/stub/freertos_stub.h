/* 只给 tools/fw_compile_check.py 用的假 FreeRTOS 头（FreeRTOS.h / task.h / queue.h 都转到这）。 */
#ifndef STUB_FREERTOS_STUB_H
#define STUB_FREERTOS_STUB_H

#include <stdint.h>

typedef void *TaskHandle_t;
typedef struct { uint32_t dummy; } QueueStub_t;
typedef QueueStub_t *QueueHandle_t;
typedef int BaseType_t;
typedef uint32_t TickType_t;

#define pdPASS        1
#define pdFAIL        0
#define portMAX_DELAY 0xFFFFFFFFUL

BaseType_t xTaskCreate(void (*fn)(void *), const char *name, uint16_t stack_depth, void *arg,
                       int prio, TaskHandle_t *handle);
void vTaskStartScheduler(void);
void vTaskDelay(TickType_t ticks);
QueueHandle_t xQueueCreate(uint16_t len, uint16_t item_size);
BaseType_t xQueueReceive(QueueHandle_t q, void *item, TickType_t wait);
BaseType_t xQueueSend(QueueHandle_t q, const void *item, TickType_t wait);

#endif /* STUB_FREERTOS_STUB_H */
