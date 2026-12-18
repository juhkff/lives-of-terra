# Cursor、DSH 与 Claude Code 项目角色

- 状态：历史验证。工具专属目录已移除，当前使用[公共预设](../../../.agents/presets.md)。
- 创建与更新日期：2026-12-18
- 依据：[公共预设](../../../.agents/presets.md)、[上一轮入口](../completed/2026-12-18-harness-adapters.md)

## 目标与验收

- [x] 核对当前安装和项目文件发现规则。
- [x] 三个工具各接入五个角色，复用公共规则，说明只读权限边界。
- [x] 验证运行时发现、配置对应与角色限制，记录未实测部分，复查差异并交接。

## 问题与决定

使用仓库内的子代理文件和 DSH 项目技能，保持个人配置不变。

## 验证与交接

2026-12-18 完成[各工具角色对照及用法](../../../.agents/README.md)。

- DSH Web 0.3.0-rc.4 的 `@deepseek-ai/dsh-skill-filesystem` 在项目根目录扫描 `.dsh/skills` 与 `.agents/skills`。会话目录更新后显示五个入口，实际加载了 `terra-developer`。只读靠指令约束。未安装全局预设。
- 在临时目录用官方 Claude Code 2.1.352 执行 `claude plugin validate .claude/agents` 通过。`claude agents` 需要终端，`claude agents --json` 返回空活动会话列表。改用 stream-json 的 `initialize` 控制请求，确认 `agents` 返回五个项目角色名和描述。没有发起模型调用。
- 本机 Cursor 3.33.17 桌面启动器未提供项目子代理查询命令。三个工具共 15 份文件用临时 `yaml@2` 解析成功。Cursor 仅验证配置，未在界面派工。各工具的只读限制均核对声明，未实测写入拦截。临时包已清理，项目没有新增依赖。
- `PYTHONPATH=pipeline python3 -B -m unittest discover -s tests -q` 当时共 318 项通过，81.106 秒。标准错误包含既有缺库反例。角色配置测试已随专属目录移除。业务下一步见[项目进度](../../progress.md)。
