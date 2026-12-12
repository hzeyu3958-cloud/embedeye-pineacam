"""pcamp —— 松果CAM (PineaCam / MaixCAM2) 自研应用的公共模块。

所有接口都按真机 MaixPy 4.12.6 实测与官方预装应用 (map_demos) 的用法编写：
  - 屏幕不走 maix Player（会全程持 GIL），播放统一走 aplay 子进程；
  - 摄像头拍完必须 close() 再请求模型，否则容易触发 AX_POOL 错误；
  - 使用摄像头/麦克风/模型期间写 /maixapp/modelbest/run/busy，防止 OTA 中途升级。
"""
