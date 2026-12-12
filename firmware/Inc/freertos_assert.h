/* 让 configASSERT 在串口上说话（F08 用）。
 *
 * CubeMX 生成的 FreeRTOSConfig.h 默认是：
 *     #define configASSERT( x ) if ((x) == 0) { taskDISABLE_INTERRUPTS(); for( ;; ); }
 * 断言触发之后只是静默死循环，串口一行都不出，现场看起来就是“程序停住了”。
 *
 * 改法：在 Core/Inc/FreeRTOSConfig.h 的 USER CODE 区（或文件末尾 #endif 之前）加两行：
 *     #include "freertos_assert.h"
 *     #undef  configASSERT
 *     #define configASSERT( x ) do { if ((x) == 0) { fault_assert(__FILE__, __LINE__); } } while (0)
 *
 * 只在 FAULT_ID=8 的工程里必须改；别的故障改了也无害（断言只会在真出错时打一行）。
 */
#ifndef FREERTOS_ASSERT_H
#define FREERTOS_ASSERT_H

/* 打印 "[fatal] assert failed at queue.c:1234"，然后关中断停在这里 */
void fault_assert(const char *file, int line);

#endif /* FREERTOS_ASSERT_H */
