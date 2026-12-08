# 维什戴尔短传与逐句证据

- 状态：已完成
- 创建日期：2026-12-07
- 更新日期：2026-12-07
- 关联：[列传设计](../../design.md#8-列传生成版本与缓存)

## 目标与验收

- [x] 完成五句短传，逐句列出断言、证据性质及固定原文位置。
- [x] 在隔离账本更正一处人物归属，核对只有使用该归属的句子进入待复查。
- [x] 校验出处、失效范围及回归，记录可复现入口。

## 实施

用人工核对的断言和样稿试走短传流程。内部报告保存证据地址与摘要。使用人物归属报告和追加账本检查依赖。

## 验证记录

- 人工核对更名、伦蒂尼姆合作、临床诊断及赠名场景。[样稿定义](../../../tests/fixtures/w_biography.json)保存五句正文及其证据位置。档案入口同时记录 JSON Pointer、字节范围和原始行号。
- 在隔离账本把第 316 行的说话人标为待确认。检查报告和网页均只标记第四句，其余四句可继续查阅。原文库与正式更正账本的文件摘要前后一致。
- 专项 2 项通过。全套执行 `PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=error::ResourceWarning PYTHONPATH=pipeline python3 -m unittest discover -s tests -q`，271 项通过，用时 63.518 秒。
- 深色页面改版后，短传专项 2 项通过。Chromium 在桌面和 390px 窗口验证了点击和键盘展开、出处链接及第四句复查标记。

## 交接

从仓库根目录运行以下命令可重建阅读稿。示例中的账本路径用于本样稿。

```bash
PYTHONPATH=pipeline python3 -m lot.biography_sample \
  --db data/records/raw.sqlite3 --ledger data/records/w-biography.sqlite3 \
  --people tests/fixtures/person_expansion.json --draft tests/fixtures/w_biography.json --html
```

省略 `--html` 可保存逐句证据报告。持有该报告时，可将 `--draft` 指向报告并加 `--review` 检查归属变动。`--review --html` 输出带复查标记的阅读稿。本轮实际产物保存在 `data/derived/w-biography-2026-12-07.FJ9oHe/`。

深色阅读稿和复查演练位于 `data/derived/w-biography-dark-2026-12-07/`。点任一句可展开对应出处。
