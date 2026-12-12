# 示例记录

这个目录用来放**真实**的提问记录，供没有板子的人在电脑上回放：

```bash
python tools/replay.py samples/records/<目录名>
```

一条记录就是 `data/records/<时间戳>_board/` 整个目录，六个文件（`meta.json`、`photo.jpg`、
`serial.txt`、`messages.json`、`response.txt`、`answer.json`）。

## 现在为什么是空的

记录必须来自真实的模型调用。没有 API Key、没有板子的时候，这里不放占位数据——
编一段模型回答进来，回放能跑通，但那是假证据。

采集方法：`docs/reproduce.md` 路线二第 5 步，在板子上问一次，把记录目录拷过来。
建议第一批放两条：

1. 一条真实故障（比如 F01 串口乱码或 F06 HardFault），能看到完整的照片和串口。
2. 一条正常板子（N01），用来对照「没毛病」的时候模型怎么答。

放进来之前检查一遍：没有 API Key、没有 Token、照片里没有人脸、没有问题之外的隐私信息。
