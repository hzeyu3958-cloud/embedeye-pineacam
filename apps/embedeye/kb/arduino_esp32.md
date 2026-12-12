# Arduino 与 ESP32

## 电脑识别不到串口（没有 COM 口）
tags: Arduino,COM口,串口号,识别不到,找不到端口,驱动,CH340,CP2102,USB线,充电线,端口
要点：两个最常见的原因：USB 线只能充电、没有数据线（板子灯亮但电脑没反应），换一根数据线；缺少串口芯片驱动，安装 CH340 或 CP210x 驱动。在设备管理器里查看“端口（COM 和 LPT）”，带黄色感叹号的设备就是驱动没装好。避免使用 USB 集线器，直接插在电脑上。

## 上传失败：Connecting / Timed out waiting for packet header
tags: 上传失败,上传不进去,Connecting,连接失败,Failed to connect,Timed out,烧录失败,下载失败,BOOT
要点：芯片没有进入下载模式。手动进入：按住 BOOT 键（有的标 IO0），点一下 RST（或 EN）键后松开，再松开 BOOT，然后点击上传。其他原因：串口监视器或串口助手占用了同一个串口，上传前要关闭；上传速度太快，改成 115200；某些板子缺少自动下载电路，可以在 EN 与 GND 之间加一个 10μF 电容。

## 上传成功但仍运行旧程序
tags: 上传成功,旧程序,没变化,不运行,RST,复位
要点：手动进入过下载模式，或使用芯片原生 USB 口烧录后，烧完不会自动复位。按一下板子上的 RST 键，或重新插拔 USB 线即可。

## 编译报错 was not declared in this scope / 找不到库
tags: Arduino,编译失败,编译报错,was not declared,No such file,库,缺少库,头文件,exit status 1
要点：代码用到的第三方库没有安装，在“工具 → 管理库”里搜索并安装 #include 对应的库；开发板支持包没有安装或版本不对，在“开发板管理器”里安装。查看编译输出时要往上翻，找到第一条 error，后面的错误多半是由它引起的。

## 新版核心不兼容旧代码（ESP32 Arduino 3.x）
tags: ESP32,版本,核心,3.x,2.x,ledcSetup,ledcAttach,API,不兼容,升级
要点：ESP32 的 Arduino 核心从 2.x 升级到 3.x 后，不少函数改名或移除，例如 PWM 的 ledcSetup、ledcAttachPin 改为 ledcAttach。两种处理方法：把核心版本降回 2.0.x，或按新版的 API 修改代码。

## Sketch too big（程序太大）
tags: Sketch too big,太大,分区表,Partition Scheme,Flash,装不下,程序太大
要点：ESP32 默认的 Flash 分区留给单个程序的空间有限，即使模块有 4MB 或更多 Flash。在“工具 → Partition Scheme”里选择 Huge APP（3MB No OTA）等分区方案可以释放空间，也可以去掉用不到的库并开启代码体积优化。

## 串口乱码
tags: 乱码,波特率,串口监视器,115200,74880,garbage
要点：代码里 Serial.begin(115200) 的数值必须与串口监视器右下角选择的波特率一致。ESP32 上电最初的一小段启动信息固定用 74880 波特率输出，开头出现一两行乱码属于正常现象。供电不足也会导致串口数据出错。

## 一开 WiFi 或摄像头就重启（欠压）
tags: Brownout,欠压,重启,掉电,电压跌落,brownout detector was triggered,供电,电流,复位
要点：串口出现 Brownout detector was triggered，说明瞬间电流过大把电压拉低了。开启 WiFi 射频校准时峰值电流可达几百毫安。处理：使用粗一点的 USB 数据线，插在电脑主板的后置 USB 口，或使用能提供 5V/2A 的独立电源；电机、舵机等外设必须独立供电。

## 接上外设后无法启动或死机（Strapping 引脚）
tags: Strapping,启动引脚,启动失败,死机,外设,上电,GPIO0,GPIO12,GPIO34,引脚冲突
要点：部分引脚在上电瞬间的电平决定芯片的启动模式和 Flash 电压，外设上的电阻会把电平拉错，导致芯片进入错误状态。经典 ESP32 的启动相关引脚有 GPIO0、2、5、12、15，GPIO6~11 接内部 Flash，GPIO34~39 只能输入；ESP32-S3 的启动相关引脚有 GPIO0、3、45、46，GPIO12~17 接内部 Flash，GPIO19、20 用于 USB，GPIO35~37 接高速 PSRAM。接外设时避开这些引脚。

## ESP32-S3 用原生 USB 口烧录后串口没有输出
tags: ESP32-S3,原生USB,USB CDC,串口监视器,没有输出,空白
要点：双 USB 口的 S3 开发板，插在标着 USB 的原生口时，默认不会把 Serial 的输出转发到 USB 虚拟串口。在“工具”菜单里把 USB CDC On Boot 设为 Enabled 后重新烧录即可。需要摄像头或大缓冲区时报 PSRAM ID read error，是 PSRAM 选项选错（如 S3 N16R8 应选 OPI PSRAM）。

## Task watchdog got triggered（任务看门狗触发）
tags: 看门狗,watchdog,wdt,死循环,空闲任务,重启,ESP32
要点：ESP32 的 Arduino 程序运行在 FreeRTOS 之上，如果 loop() 里有不带延时的长循环，空闲任务得不到运行，看门狗就会让芯片复位。在长循环里加 delay(10) 或 vTaskDelay(1) 让出 CPU。看门狗是最后一道防线，不要通过关闭它来掩盖问题。

## WiFi 连不上
tags: WiFi,连不上,无线,2.4G,5G,SSID,密码,WiFi.status,断开
要点：ESP32 只支持 2.4GHz 网络，不支持 5GHz，手机热点要选 2.4GHz 频段；SSID 和密码区分大小写；路由器开启了 AP 隔离或 MAC 过滤时需要把设备加入白名单；需要网页认证的校园网或公司网络无法直接使用。打印 WiFi.status() 的返回值可以区分“正在连接”“认证失败”“找不到网络”。访问 https 网址要使用支持 TLS 的客户端类。

## ESP-IDF 环境
tags: ESP-IDF,idf.py,不是内部或外部命令,环境,安装
要点：idf.py 等命令只在配置过环境的终端里可用。Windows 上使用开始菜单里的 ESP-IDF PowerShell 或 CMD 快捷方式启动终端，或运行工程目录下的 export.bat / export.ps1。
