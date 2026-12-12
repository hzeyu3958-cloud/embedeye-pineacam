# FreeRTOS

## 任务不运行或只运行一次
tags: 任务,不运行,不执行,优先级,调度,调度器,vTaskDelay,osDelay,FreeRTOS,RTOS,任务创建,xTaskCreate,osThreadNew
排查清单：是否调用了 vTaskStartScheduler()（CubeMX 生成的是 osKernelStart()）；任务函数必须是无限循环，不能 return；循环里要有 vTaskDelay / osDelay 这类阻塞延时让出 CPU；任务栈给得太小会溢出；高优先级任务不延时会把低优先级任务饿死。任务创建后所有任务都不运行，检查 SysTick、PendSV、SVC 三个中断是否被 FreeRTOS 接管（见“调度器启动就崩溃”）。

## 任务优先级的方向
tags: 优先级,数值,哪个高,高优先级,低优先级,饿死,osPriority
要点：原生 API 里数值越大优先级越高，0 是空闲任务；CubeMX 的 osPriority 同样是数值越大越高（osPriorityRealtime 最高，osPriorityLow 最低）。而 Cortex-M 的中断优先级（NVIC）正好相反，数值越小越高，两者不要混淆。同优先级的任务按时间片轮转。

## 任务栈大小与栈溢出
tags: 栈,栈大小,栈溢出,stack,内存不足,创建失败,HIGH_WATER,configCHECK_FOR_STACK_OVERFLOW
要点：任务里调用 printf、sprintf 等格式化函数，或定义较大的局部数组，非常消耗栈。开启 configCHECK_FOR_STACK_OVERFLOW 为 2，溢出时会进入钩子函数；用 uxTaskGetStackHighWaterMark() 查看剩余栈空间，预留约 30% 余量。大数组改成 static 或全局变量。

## 中断中使用 FreeRTOS API
tags: 中断,ISR,中断里,FromISR,回调,串口中断,定时器中断,xQueueSendFromISR,portYIELD_FROM_ISR
要点：中断服务函数里只能用名字带 FromISR 的 API，调用后检查 xHigherPriorityTaskWoken 参数，为真时调用 portYIELD_FROM_ISR 触发任务切换。在 ISR 里调用任务版本的 API 会触发断言或系统崩溃。

## 中断优先级与 configMAX_SYSCALL_INTERRUPT_PRIORITY
tags: configMAX_SYSCALL,中断优先级,数值,大于等于,NVIC,断言,FromISR 失效
要点：需要调用 FreeRTOS API 的中断，在 CubeMX 或代码里设置的优先级数值必须大于或等于 configMAX_SYSCALL_INTERRUPT_PRIORITY（通常为 5）。如果设成 0~4 这类更高的优先级，临界区保护对这些中断不起作用，轻则数据错乱，重则断言失败。

## 调度器启动就崩溃 / 返回
tags: 启动,崩溃,vTaskStartScheduler,返回,空闲任务,堆不足,SysTick,PendSV,SVC,向量表,进入 HardFault
要点：如果堆空间不够创建空闲任务（和定时器任务），vTaskStartScheduler() 会直接返回，可以在它后面加一个空循环方便发现；解决办法是加大堆或减少任务。调度器启动第一个任务时就 HardFault，多数是三个系统中断的处理函数没映射：在 FreeRTOSConfig.h 里把 xPortSysTickHandler、xPortPendSVHandler、vPortSVCHandler 映射到 CMSIS 的中断函数名，并删除 stm32xx_it.c 里对应的空函数。

## 信号量、队列与同步
tags: 信号量,队列,互斥,互斥锁,死锁,xSemaphore,queue,osSemaphore,osMessage,osMutex,二值信号量,计数信号量,事件
要点：二值信号量用于“事件通知”，计数信号量用于资源计数，互斥锁用于保护共享资源并带优先级继承，队列用于在任务之间传递数据的副本。最常用的模式：中断里 Give，任务里 Take。不要在没有判断的情况下重复 Give 二值信号量。

## 死锁与优先级翻转
tags: 死锁,优先级翻转,互相等待,卡住,优先级继承,互斥量,拿不到锁
要点：死锁的典型原因是两个任务以不同顺序获取两把锁，或拿到锁之后在某条路径上没有释放；所有等待都设置超时时间，拿到锁后用完立刻释放。优先级翻转是低优先级任务占着资源、被中优先级任务抢占，导致高优先级任务长时间等待；保护共享资源用互斥量而不是二值信号量，它有优先级继承机制。

## 队列写入失败或数据错乱
tags: 队列,写入失败,队列满,数据丢失,数据错乱,xQueueSend,超时
要点：队列满了且等待时间为 0 就会写入失败，可以加大队列长度或设置合理的阻塞时间。多个任务往同一个队列写数据本身是安全的，但“读取、判断、再写入”这类组合操作需要加锁保护。在中断里要用 xQueueSendFromISR。

## 多任务共用硬件资源
tags: 共用,硬件资源,SPI,I2C,串口,冲突,数据混乱,互斥,同时访问
要点：多个任务同时操作同一个 SPI、I2C 或串口外设时，指令会互相穿插，从设备无法识别。给每个外设配一把互斥锁，访问前获取、访问后释放，并且等待要带超时。

## 延时函数与滴答
tags: 延时,vTaskDelay,osDelay,HAL_Delay,pdMS_TO_TICKS,节拍,tick,configTICK_RATE_HZ
要点：vTaskDelay(pdMS_TO_TICKS(n)) / osDelay(n) 会让任务阻塞并让出 CPU；在任务里用 HAL_Delay 是忙等，这段时间同核的其他任务无法运行。节拍频率 configTICK_RATE_HZ 默认 1000，即 1 个 tick 为 1ms；改为 100 后 osDelay(1) 实际是 10ms。

## 内存管理：堆方案与创建任务的方式
tags: 堆,heap,heap_4,malloc,pvPortMalloc,内存碎片,静态创建,xTaskCreateStatic,configTOTAL_HEAP_SIZE
要点：FreeRTOS 提供 heap_1 到 heap_5 五种内存管理实现，一般工程用 heap_4（会合并相邻空闲块，减少碎片）。动态创建任务的栈和任务控制块从 FreeRTOS 的堆里分配，堆不够时创建失败；用 xTaskCreateStatic 由用户提供内存，适合内存紧张或可靠性要求高的场合。

## 看门狗与任务监控
tags: 看门狗,IWDG,喂狗,重启,任务卡死,监控
要点：在 RTOS 里通常由一个低优先级任务或定时器负责喂狗，并检查各个关键任务是否在正常运行（例如任务定期递增一个计数器）。高优先级任务死循环不延时会导致喂狗任务得不到运行而复位，这本身也是发现“饿死”问题的一个信号。
