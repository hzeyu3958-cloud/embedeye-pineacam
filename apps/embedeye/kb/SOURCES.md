# 知识库资料来源

条目由我们根据下列公开资料整理、核实后用自己的话重写，只保留技术事实和排查步骤，不照搬原文。

| 主题 | 参考来源 |
|---|---|
| FreeRTOS 任务、栈、中断、优先级 | FreeRTOS 官方中文文档「故障排除」；FreeRTOS 内核文档；EET-China「FreeRTOS 经典问题汇总」；21IC「FreeRTOS 入门常见问题与解决方案」 |
| Keil / 链接报错（L6218E、L6200E、L6406E、#5、#20、#65） | 微信公众号「Keil MDK 避坑指南」「Keil 一编译就报错：6 种常见错误」；Proteus8 论坛「keil5 的错误与警告大全」；CSDN「STM32 链接错误 L6218E 详解」「STM32F407 工程模板构建」 |
| STM32 卡死、HardFault、反复重启、外设没反应 | 微信公众号「STM32 调试技巧：程序卡死从哪里排查」；CSDN「STM32 死机与硬件故障全套排查方案」「90% 的坑都是基础没搞懂」；一牛网「STM32 为什么反复重启」；rubbishbro「stm32 调试指南」 |
| C 语言易错点 | CSDN「C 语言陷阱大全」「C 语言新手高频错误清单」「C 语言常见错误解析与避坑指南」 |
| Arduino / ESP32 | 微信公众号「ESP32 新手必踩的 12 个坑」；硅基部落「ESP32 常见问题与故障排查」；OceanRemote「ESP32 Common Problems」 |
| 51 单片机 | CSDN「51 单片机入门完整指南」「51 单片机入门：60 秒计时器」「从 GPIO 到项目实战」；微信公众号「51 单片机入门避开 7 个低级错误」；21IC「51 单片机晶振问题总结」 |
| OLED、传感器、I2C | TrueSight「0.96 寸 OLED 地址不只是 0x3C」；Robotics Engineering「SSD1306 OLED stays blank」；Universal Solder「Common Sensor Problems」；CSDN 问答「OLED I2C 通信失败常见原因」 |
| 电路基础、面包板、LED、数码管 | 上述资料中的相关章节，以及通用的电路常识（欧姆定律、上下拉、共地、电平匹配） |

## 维护

- 新增条目：在对应文件里加一个 `## 标题` 小节，下一行写 `tags: 关键词, …`，然后写正文（建议 2~5 行）。
- 自测：`python tools/test_kb.py`，会打印每个示例问题命中的条目。
- 模型只在检索到相关条目时才会引用它；条目写错会直接导致回答出错，所以修改前先核实事实。
