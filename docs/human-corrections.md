# 文本节点校正使用说明

目前以三段剧情、六个档案/语音容器验证交互。正常页面只展示可阅读的内容节点；修改只影响展示，不改固定原文、条件源值或人物身份，也不自动成为已审核事实。

## 日常使用

维护者在仓库根目录启动一次本机服务，浏览器打开输出地址：

```bash
PYTHONPATH=pipeline python3 -m lot.node_editor --db data/records/raw.sqlite3 --ledger data/records/corrections.sqlite3 --port 8765
```

1. 在篇章导航选择内容，深色页面按对话平铺正文；搜索只筛选当前篇章。
2. 点击一段对话展开详情，选择“修改”，在原位置编辑后点“保存”。键盘也可展开；只有服务确认写入后才显示“已保存”，刷新或重启后仍保留。
3. 展开后可核对原文和修改历史；源脚本进一步按需查看，不用理解目标编号或版本字段。日常阅读时不常驻显示这些内容和编辑按钮。
4. 当前生效的人工校正以暖色和“已校正”标记提示。点“恢复原文”后取消高亮，旧记录仍保留；只有历史或尚未应用的不同修订不标成已校正。
5. 编辑人可在“编辑设置”填写一次，不必每段重填；说明可选。正常操作不需要导出文件、导入包或运行重建命令。

空行不单列为正文节点；演出、控制信息以及条件/元数据默认隐藏，勾选“显示场景信息”才显示。当前沿用已验收的对白/叙述片段和档案/语音正文块，尚未做新的语义分段。条件及元数据只读。

## 保存失败或出现不同修改

失败时输入留在编辑区，不会显示保存成功。不要先关闭页面，保留输入后重试。

如果这段文字已在其他页面改动，页面展示最新内容供比较。可以明确采用最新内容，或核对后保留自己的修改再保存；不会静默覆盖。源/规则变化或已有不同修改时也需要先复核，系统自动处理背后的记录关系。

同一篇章的其他节点变化不使当前节点过期。对同一节点的并发核对和追加在一个 SQLite 写事务完成；客户端不能自行指定来源、版本或修订图。

## 当前边界

服务仅绑定 `127.0.0.1`，用于本机内部编辑；公开网站仍按 Astro 静态站建设。公网编辑的账户、权限和部署尚未实现，不应将当前服务转发为公网编辑后台。服务启动时固定本轮源/规则基准，更新处理代码或导入新源后需重启并重新核对旧修订。

节点保存立即进入账本并反映在在线节点页；已经导出的历史报告保留原样，其依赖状态可查询并另行重建。依赖追踪仍只覆盖已登记样本及最近基准，不能自动发现未登记的新源/规则，完整范围消失尚无完整失效登记。人物、断言、事件和列传节点随对应阶段接入同一交互。

直接保存闭环见 [节点编辑任务](plans/completed/2026-12-04-node-editor.md)，当前视觉和展开交互见 [深色对话任务](plans/completed/2026-12-04-dialogue-theme.md)。旧离线页的下载/重新打开验收边界保留在前序记录，不等于当前节点页的浏览器验收结果。

## 维护操作与旧离线工具

下列操作用于备份、迁移、对照报告及诊断，不是普通用户的保存步骤。导出文件和报告目录必须尚不存在：

```bash
# 备份全部校正历史
PYTHONPATH=pipeline python3 -m lot.corrections export --db data/records/corrections.sqlite3 --output data/derived/corrections-backup-new.json

# 导入完整备份；同一包重复导入幂等
PYTHONPATH=pipeline python3 -m lot.corrections import --db data/records/corrections.sqlite3 --input /absolute/path/to/corrections.json

# 重建并整组登记对照报告
PYTHONPATH=pipeline python3 -m lot.correction_report --db data/records/raw.sqlite3 --ledger data/records/corrections.sqlite3 --output data/derived/corrected-reading-new

# 查看过期报告及受影响范围
PYTHONPATH=pipeline python3 -m lot.corrections status --db data/records/corrections.sqlite3
```

报告含 `editor.html`、`comparison.html`、`reading.md`、`samples.json`、`corrections.json`、`dependencies.json`。旧 `editor.html` 仍按导出包再导入的方式工作，仅保留为底层工具；不要把旧页的草稿提示误认为已经入库。输出存在不证明登记成功，须以命令成功和账本状态为准。

底层契约见 [账本决策](decisions/0003-human-correction-ledger.md)，交互调整见 [节点编辑决策](decisions/0004-node-editing-interface.md)。前序演示保留于忽略的 `data/derived/human-corrections-2026-12-02/`，其演示账本与正式账本分开，不作为项目采信结论；历史验收见 [前序记录](plans/completed/2026-12-02-human-corrections.md)。
