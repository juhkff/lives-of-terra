# 在新工具里接手

打开仓库根目录。能自动读 [AGENTS.md](../AGENTS.md) 的工具直接使用项目约定。[CLAUDE.md](../CLAUDE.md) 和 [GEMINI.md](../GEMINI.md) 仅引用同一份约定。未自动加载时可以在新会话中发送下面这句话。

> 请读根目录 AGENTS.md，按 .agents/presets.md 的「接手」恢复进度，告诉我下一步和当前缺少的资料。先只读。

[公共预设](presets.md)提供接手、开发、材料试验、主笔和审稿五种工作方式。可直接说「按开发预设修复……」或「按审稿预设检查……」。接手和审稿要求只读，权限由宿主控制。换机器前请一并迁移 `.agents/`。

## 哪些内容放在哪里

| 想复用的内容 | 维护位置 |
|---|---|
| 任务状态和未完成工作 | [项目进度](../docs/progress.md)与活动计划 |
| 开发与交付方法 | [开发流程](../docs/development.md)与[接手和交接](workflows/session.md) |
| 列传写法、审稿和主笔顾衡 | [列传技能](skills/terra-biography-writing/SKILL.md)及其链接的人设 |
| 材料抽取、复核、选材 | [试验技能](skills/terra-material-trial/SKILL.md)和[模型运行记录模板](presets/material-trial.json) |
| 本机检查、备份和换机 | [工作区恢复](../docs/workspace-recovery.md) |

新增技能放在 `skills/<名称>/SKILL.md`，开头给出同名 `name` 与说明触发场景的 `description`，正文说明输入、操作、验收与失败处理。依赖用仓库相对链接，在根协作约定中给出手动入口。密钥、账号和个人权限留在本机。
