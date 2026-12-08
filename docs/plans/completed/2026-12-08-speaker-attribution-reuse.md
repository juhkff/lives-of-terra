# 发言复核沿用人工归属

- 状态：已完成
- 关联：[本机校正台](../../editor-workflows.md)

按原始文件版本和行号复用生效的人工署名归属。进入发言复核时刷新列表，显示已归属的来源。撤回、更正为待确认及互相矛盾的人工归属均需明确呈现。

- [x] 验证保存、复用、撤回、冲突和旧页面写入。
- [x] 更新交接说明并验证当前工作入口。

`PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=error::ResourceWarning PYTHONPATH=pipeline python3 -m unittest discover -s tests` 通过 292 项。专项测试覆盖版本和物理行不匹配、重复写入拒绝、撤回及既有决定冲突。

390px Chromium 使用隔离账本，在两个样本共有的实际对白上写入验收修订。重新打开复核页后，待确认从 638 条降到 637 条，旧页面的重复写入返回 409，撤回后恢复为 638 条。
