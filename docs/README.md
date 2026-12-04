# 文档索引

新会话从根目录 [AI 协作约定](../AGENTS.md) 开始，再按下面的职责查找资料。

| 文档 | 职责 | 何时更新 |
|---|---|---|
| [设计方案](design.md) | 已确认的目标、原则、数据语义和验收要求 | 设计发生实质变化时 |
| [项目进度](progress.md) | 当前完成情况、未完成项、下一步和待定事项 | 任务完成、暂停或状态改变时 |
| [开发流程](development.md) | AI 和人如何计划、实施、验证、评审和交接 | 协作方式变化时 |
| [任务模板](plans/TEMPLATE.md) | 任务目标、范围、步骤、验收和验证记录 | 模板需要改善时 |
| [语料恢复记录](plans/completed/2026-11-30-source-recovery.md) | 已完成的固定源恢复与校验依据 | 保留实际验证记录 |
| [原文记录验收](plans/completed/2026-11-30-raw-records.md) | 剧情 txt 的版本、行号、显示名索引与全量核对记录 | 保留实际验证记录 |
| [结构化原文验收](plans/completed/2026-11-30-structured-records.md) | 档案/语音字段地址、源结构体检、样本及全量核对记录 | 保留实际验证记录 |
| [阅读稿小样本](plans/completed/2026-12-02-compact-samples.md) | 三段剧情与六个字段容器的转换、对照报告、问题修正和验收 | 保留实际验证记录 |
| [人工校正验收](plans/completed/2026-12-02-human-corrections.md) | 小样本校正账本、编辑器、重建、撤回、冲突与依赖验收 | 保留实际验证记录 |
| [人工校正使用说明](human-corrections.md) | 文本节点直接编辑、保存、恢复及维护操作 | 操作或实现边界改变时 |
| [文本节点编辑验收](plans/completed/2026-12-04-node-editor.md) | 正文节点页、直接保存、并发及桌面/手机真实浏览器验收 | 保留实际验证记录 |
| [深色对话节点验收](plans/completed/2026-12-04-dialogue-theme.md) | 游戏终端视觉、对话平铺、展开与人工校正提示色 | 保留实际验证记录 |
| [剧情转换体检与全量输入验收](plans/completed/2026-12-04-corpus-conversion.md) | 全量只读体检、真实难例与自动阅读输入的验收 | 保留实际验证记录 |
| [高频演出语法验收](plans/completed/2026-12-04-playback-rules.md) | `charslot`、字幕的独立金标、规则边界、全量迁移与重验 | 保留实际验证记录 |
| [开发期转换编号](plans/completed/2026-12-04-conversion-version.md) | 保持 v1、以代码哈希区分实现与历史金标的核对 | 保留实际验证记录 |
| [剧情转换使用说明](corpus-reading.md) | 自动底稿的生成/审计、未知语法、来源角色与校正适用性边界 | 操作或质量边界改变时 |
| [本轮流程整理记录](plans/completed/2026-11-30-document-workflow.md) | 已完成任务的验收与交接示例 | 保留实际验证记录 |
| [文档驱动开发决策](decisions/0001-document-driven-development.md) | 开发方式的选择及原因 | 决策被替代时关联新记录 |
| [结构化原文地址决策](decisions/0002-json-source-addresses.md) | JSON Pointer、字节区间及解析版本的约定 | 决策被替代时关联新记录 |
| [人工校正账本决策](decisions/0003-human-correction-ledger.md) | 独立账本、适用性、修订与整组依赖登记的约定 | 决策被替代时关联新记录 |
| [节点编辑交互决策](decisions/0004-node-editing-interface.md) | 正文优先、直接保存和内部写接口边界 | 决策被替代时关联新记录 |
| [历史交接存档](archive/handoff-2026-11-30.md) | 原始讨论脉络、历史取数和体检信息 | 仅修正链接或明确的存档错误 |

## 目录约定

```text
README.md                  项目入口
AGENTS.md                  AI 开工约定
docs/
  README.md                文档索引
  design.md                当前设计
  progress.md              当前状态
  development.md           开发流程
  plans/
    TEMPLATE.md            任务模板
    active/                未完成的任务计划，包含待开始和进行中的任务
    completed/             已完成任务及验证记录
  decisions/               按编号记录的重要决策
  archive/                 已被替代的背景与交接材料
```

完成的任务计划移到 `docs/plans/completed/`，并更新引用。代码、测试和数据目录随所在阶段的实现建立；目录不存在时不能写成已实现。

设计约束以设计方案为准，当前状态以项目进度为准；具体任务证据写进对应计划，取舍理由写进决策。历史存档帮助解释来由，不维护另一份实时进度。
