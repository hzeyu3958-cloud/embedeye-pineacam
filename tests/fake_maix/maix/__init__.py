"""电脑上的 maix 桩：只实现 embedeye / pcamp 用到的接口，让无板环境也能导入和测试。

真机上是 MaixPy 的 C 扩展；这里用纯 Python 模拟，行为尽量贴近（画布、触摸、摄像头）。
"""
FAKE = True
