# 故障集

12 个固定用例，编号与 `firmware/` 的 `FAULT_ID` 一一对应。每个用例跑三组：

- A 组：只拍照（不给知识库、不给串口）
- B 组：拍照 + 知识库
- C 组：拍照 + 知识库 + 串口

同一用例的三组必须共用同一个问题、同一张照片，历史问答留空。

## 目录

```
testcases/F01/
├── case.yaml      固定问题、参考根因、合格要点、注入方法、接线
├── photo.jpg      相机拍的照片（人工采集）
└── serial.txt     相机录到的串口输出（人工采集）
```

## case.yaml 字段

| 字段 | 用途 |
|---|---|
| `id` | 用例编号，必须和目录名一致 |
| `group` | `fault`（F01–F10）或 `negative`（N01/N02） |
| `fault_id` | 对应固件编译宏；negative 为 0 |
| `title` | 一句话说明，只给人看 |
| `question` | **进提示词**，固定不变 |
| `root_cause` | 参考根因，只给评卷人看 |
| `acceptable_points` | 合格答案要点，只给评卷人看 |
| `injection` | 怎么造这个故障（烧哪个 FAULT_ID / 动哪根线） |
| `wiring` | 这个用例需要的接线 |
| `serial_expected` | 串口能提供多少线索：`能` / `弱` / `否` |
| `photo`、`serial` | 数据文件名，相对用例目录 |

## 防泄漏

只有三样东西能进提示词：`question`、`photo.jpg`、`serial.txt`。

编号、标题、根因、合格要点、注入方法、目录名都只能给人看。照片里不能出现 `FAULT_ID`、
用例编号、故障标签、人脸；屏幕或串口窗口拍到日志时，也只许出现普通学生会看到的输出。

`tests/test_t4_cases.py` 会检查问题里没有编号和答案。

## 采集要求

1. 固件按 `injection` 编译烧录，按 `wiring` 接好，再把板子摆到镜头前拍照。
2. `photo.jpg` 用相机端拍完直接从 `data/records/<时间>/photo.jpg` 拷过来，不要美颜、不要裁剪。
3. `serial.txt` 从 `data/records/<时间>/serial.txt` 拷过来。乱码也要原样保留——F01 的价值就在乱码。
   用 USB-TTL 抓也行，但格式要一致（UTF-8 尽力解码，二进制片段保留）。
   **采 F01 必须关掉自动波特率**：应用默认会自己试 9600/19200/…，一开着就把 F01 的乱码
   解成正常文字，C 组拿到的就不是故障了。采集时把它关掉：

   ```bash
   # 应用里关（config.json 或环境变量）
   "ee_serial_auto_baud": false        # 或 PINEACAM_EE_SERIAL_AUTO_BAUD=0
   ```

   也可以用固定速率单独抓一份（不做任何切换）。脚本依赖板上的 `maix`，**要在板子上跑**：

   ```bash
   # 电脑上：把脚本拷到板子
   scp tools/capture_serial.py root@10.113.34.1:/root/
   # 板子上：按固定速率读 8 秒
   ssh root@10.113.34.1 "python3 /root/capture_serial.py --seconds 8 --out /root/serial.txt"
   # 电脑上：拷进用例目录
   scp root@10.113.34.1:/root/serial.txt testcases/F01/serial.txt
   ```

   `--baud` 必须跟这个用例的固件一致（F01 是 9600，其余 115200），拷回时把目录换成对应编号。
4. 一个用例采集完再换下一个，别在同一个目录里混两套数据。**每换一个用例都手动按一次目标板的
   复位键**：自动复位只在说“帮我检查一下这块板”（体检）时才触发，按用例问题提问不会重启板子，
   等它是等不到的。不复位的话串口缓冲里还留着上一个用例的日志，`serial.txt` 就是两套混在一起。
5. 预览页的“主动发现”提示只在本机屏幕上、只念给现场听，不进提示词，也不影响 A/B/C 三组对比；
   但它能在采集时提醒你“板子已经进 HardFault 了”，省得拍了张没故障的照片。拍对比视频时如果要
   安静，把 `speak` 关掉（`PINEACAM_SPEAK=0`）；拍分镜时留着，那段“它突然提醒你”就靠它出声。
6. 数据缺失时 `tools/eval.py` 跳过该用例并在报告里列出，**不许补造**。

如果确实要先跑通流程而没有真实数据，可以在 `case.yaml` 里加 `synthetic: true`，并自己塞一份
占位数据；评测脚本会跳过带这个标记的用例，不计入任何结果。
