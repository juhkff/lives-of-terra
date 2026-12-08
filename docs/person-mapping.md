# 人物归属小样本

样本为人物分配独立 ID。每条别名规则绑定原始显示名、固定文件版本、首尾行和证据地址。一次出现若匹配到不同人物，归属保持待定，报告列出各个候选及规则。辅助分析报告排除在样本外。

## 在编辑页改人物

从仓库根目录启动带人物样本的本机编辑页，使用样本专用账本。

```bash
PYTHONPATH=pipeline python3 -m lot.node_editor \
  --db data/records/raw.sqlite3 --ledger data/records/person-editor.sqlite3 \
  --person-sample tests/fixtures/person_expansion.json --port 8766
```

打开 <http://127.0.0.1:8766/>，点击顶部「发言复核」并点开对白。选择样本里的人物或「待确认」，填写理由并确认。展开「查看原文上下文和依据」可回查原文和修改记录。点击「撤回人工归属」可以撤回更正。与场景试跑的共同位置也可在同一列表处理。[本机校正台](editor-workflows.md)

扩展样本覆盖 11 人和 38 处署名，8 处待确认。分支相关样本核对原始条件标记及所在位置。完整分支执行与整段停用依赖仍待后续阶段。

## 命令行维护

从仓库根目录执行以下命令，使用专门的样本账本。

```bash
PYTHONPATH=pipeline python3 -m lot.person_mapping \
  --db data/records/raw.sqlite3 --sample tests/fixtures/person_sample.json \
  --ledger data/records/person-sample.sqlite3 register
```

同一命令可将 `register` 换成 `build` 只读重建，或换成 `status` 查看报告状态和受影响的出现位置。更正使用 `revise --action replace --target <目标ID> --revision <当前修订令牌> --author <修改者> --reason <理由> --evidence <证据JSON>`。指定 `--person-id` 确认归属，省略则标为待定。证据文件是一个定位数组，每条包含 `file_id` 及 `line_start`、`line_end`，或包含 `file_id`、`pointer`、`parser_version`。撤回使用 `--action retract` 和当前令牌，另提供目标、修改者和理由。

修改别名通过登记新样本生效。账本保留先前报告和当时的别名定义。受影响的旧修订进入待核，可在新基准上重新确认。报告依赖覆盖样本中登记的出现位置。
