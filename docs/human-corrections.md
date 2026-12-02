# 阅读稿人工校正使用说明

本轮支持三段剧情和六个档案/语音容器的小样本。可修订阅读文字与展示署名、调整允许的演出展示分类、添加注记和待核标记；条件及元数据源值只读。原文、旧报告、原始身份标签始终保留，展示修改不等于人物归一或已审核事实。

## 编辑与正式保存

在仓库根目录生成工作页，输出目录必须尚不存在：

```bash
PYTHONPATH=pipeline python3 -m lot.correction_report --db data/records/raw.sqlite3 --ledger data/records/corrections.sqlite3 --output data/derived/correction-workbench-new
```

用浏览器打开生成的 `editor.html`。按样本或搜索选择目标，核对自动结果、原文和地址，填写修改人、理由及文字/分类/注记，再点“加入校正包”。有冲突或版本失配时，需复核并显式确认；不会直接套用旧修订。

点“导出完整校正包”，确认下载文件已经落盘。浏览器当前输入、已加入的草稿与正式 SQLite 记录是三个不同状态；加入草稿或下载均不表示已经入库。也可“下载可重载工作页”，断网重开后继续编辑。

把下载文件放到准备导入的位置，再执行：

```bash
# 将 --input 改成实际下载路径；同一完整包重复导入幂等
PYTHONPATH=pipeline python3 -m lot.corrections import --db data/records/corrections.sqlite3 --input /absolute/path/to/corrections.json

# 重建到另一个新目录；重启 Python 进程后也会从账本恢复修订
PYTHONPATH=pipeline python3 -m lot.correction_report --db data/records/raw.sqlite3 --ledger data/records/corrections.sqlite3 --output data/derived/corrected-reading-new

# 列出各登记报告是否需更新，以及受影响 scope
PYTHONPATH=pipeline python3 -m lot.corrections status --db data/records/corrections.sqlite3

# 备份全部校正历史；输出文件必须尚不存在
PYTHONPATH=pipeline python3 -m lot.corrections export --db data/records/corrections.sqlite3 --output data/derived/corrections-backup-new.json
```

新报告包含 `editor.html`、`comparison.html`、`reading.md`、`samples.json`、`corrections.json`、`dependencies.json`。对照页显示自动结果、人工修订和原文；未知行的源告警仍保留。输出存在不证明登记成功，须以命令成功及账本状态为准。失败可能留下未登记文件，重试时使用新目录。

## 修订、撤回与历史恢复

- 新修订承接本目标全部当前末端，修改相对自动结果完整表达；未再次填写的旧覆盖不会被继承。
- “撤回当前人工覆盖／恢复自动”产生新撤回记录；导出、正式导入并重建后生效，旧记录仍可查看。
- “恢复指定历史内容”只把旧内容载入编辑区；回查当前原文、填写理由后加入新修订，不直接迁移旧版本。
- 两份独立修改未互相承接时为显式冲突。编辑器需确认全部分支后再生成承接全部末端的新决定；文件顺序和时间戳不会挑选胜者。
- 规则/源基准不符的记录保留待核。`review=needs_review` 是人工注记的复核标记，和“因版本失配而未应用”分别展示，不表示编辑过就已经采信。

## 本机验收示例

忽略的 `data/derived/human-corrections-2026-12-02/` 保存改前、四项演示修订后、撤回署名后的报告，另有导入包、撤回包、状态快照和 `verification.json`。演示账本为 `data/records/corrections-demo-2026-12-02.sqlite3`，与正式工作账本分开；示例内容明确标注验收用途，不是项目采信结论。

演示对活动第 32 行加待核展示、改主线第 9 行展示署名、给 PATCH 档案与新语音条件加注记；随后撤回署名修订。重新启动 CLI 及导入另一账本后重建一致，原文库 SHA256 未变。

## 当前边界

编辑器无联网依赖、无后台自动保存；浏览器下载与重新打开尚未经过真实浏览器自动化验收。已验证嵌入 JS 的实际 Node 操作、DOM 事件替身和 JS 包到 SQLite 的往返。

依赖追踪仅覆盖已经登记的样本和最近基准；尚未登记的新源/规则变化不会自动发现，整个 scope 全部消失尚无完整失效登记。人物、断言和列传等上层校正随对应阶段建设。记录协议与取舍见 [决策 0003](decisions/0003-human-correction-ledger.md)，本轮证据见 [验收记录](plans/completed/2026-12-02-human-corrections.md)。
