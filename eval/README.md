# 评测结果目录

`tools/eval.py` 默认把结果写到这里：`eval/run-<时间>/`。

```
eval/run-20261212_101500/
├── F01/A1.json  A2.json  A3.json      每次调用的原文、解析结果、耗时、用了什么输入
│       B1.json  B2.json  B3.json
│       C1.json  C2.json  C3.json
├── ...
├── blind.csv       打乱顺序的盲评表，只有答案没有组名
├── blind.key.csv   答案编号 → 组，打分时不要打开
└── report.md       过程数据汇总，不含质量分
```

## 一条命令

```bash
python tools/eval.py run                 # 12 用例 × 3 组 × 3 次
python tools/eval.py run --only F01,N01  # 先试两个
python tools/eval.py run --dry-run       # 只列计划，不请求模型
```

中断后重跑同一条命令就是断点续跑：已有的 json 跳过，只补没跑完的。
密钥只从 `config.json` 或环境变量 `MODELBEST_API_KEY` 读，不会写进任何结果文件。

## 三组

| 组 | 给模型什么 |
|---|---|
| A | 照片 |
| B | 照片 + 知识库检索结果 |
| C | 照片 + 知识库检索结果 + 串口日志 |

三组走的是同一个 `pipeline.diagnose`，和板子上是同一条路径，没有为评测另写提示词。

## 盲评

```bash
python tools/eval.py sheet  eval/run-20261212_101500
python tools/eval.py score  eval/run-20261212_101500/blind.csv \
                            eval/run-20261212_101500/blind.key.csv
```

`blind.csv` 里同一用例同一轮的三份答案编号 1/2/3，顺序是打乱的，没有组名。
人工按 1-5 分填「定位准确」「可执行」「无编造」，留空表示没评；`score` 只做平均。
`report.md` 不替人下结论，质量分要人打完再汇总。

## 注意

- 缺照片的用例整组跳过，缺串口的只跳过 C 组，报告里会列出来。
- 标了 `synthetic: true` 的用例一律跳过，不计入任何结果。
- 结果目录可以直接提交（json 很小），但别把合成数据的结果混进去。
