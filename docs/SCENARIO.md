# 地方验潮档案的站名方言写法和历法日期的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`check-station-alias-cells` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-tide-ledger` | `accepted`、`rejected` |
| 2 | `source-rejections` | `rejected` |
| 3 | `publish-tide-catalog` | `generation`、`applied` |
| 4 | `locate-tide-observation` | `outcome`、`scope`、`generation` |
| 5 | `check-station-alias-cells` | `status`、`violations`、`generation` |
| 6 | `record-tide-observation-lookup` | `outcome` |
| 7 | `open-repair-case` | `created` |
| 8 | `resolve-repair-case` | HTTP 409 |
| 9 | `stage-tide-ledger` | `accepted`、`rejected` |
| 10 | `publish-tide-catalog` | `generation`、`applied` |
| 11 | `check-station-alias-cells` | `status`、`violations`、`generation` |
| 12 | `locate-tide-observation` | `outcome`、`scope`、`generation` |
| 13 | `replay-reading-trace` | `changed`、`outcome` |
| 14 | `resolve-repair-case` | `status`、`report` |
| 15 | `review-reading-trace` | `review_sequence` |
