# 多工具原生入口

- 状态：历史验证。工具专属目录已移除，当前使用[公共预设](../../../.agents/presets.md)。
- 创建及更新日期：2026-12-18
- 依据：[开发流程](../../development.md)、[接手验证](../completed/2026-12-18-agent-portability.md)

## 目标与范围

让 Codex 发现五种角色，Claude Code、Gemini CLI 和 GitHub Copilot 接入同一套项目说明。保持公共预设、技能、模型与用户配置不变。

## 验收与步骤

- [x] 检查已有配置与本机 CLI。
- [x] 添加工具入口，指向统一协作文件。接手与审稿只读。
- [x] 核验 Codex 实际发现情况，静态验证其他工具的路径。记录测试、限制与下一步。

## 问题与决定

本机四种工具中仅安装 Codex CLI。采用各工具能识别的最短入口，避免复制业务规范。

## 验证记录与交接

2026-12-18 在独立临时 HOME 和 CODEX_HOME 内给本仓库设置临时信任，使用本机 Codex CLI 0.172.0。`codex debug` 不接受 `--strict-config`，分开执行 `codex app-server --strict-config --print-startup-config` 和 `codex debug prompt-input hello` 均通过。模型可见输入包含五个子代理的名称和描述、两个项目技能描述，根协作约定标题只出现一次。未发起模型调用或验证实际派工，未修改个人设置。

`PYTHONPATH=pipeline:tests python3 -B -m unittest -v test_harness_adapters test_workspace` 共 8 项通过，含公共预设与 TOML 一一对应、只读约束、导入和链接核对。未重跑全仓测试。Claude Code、Gemini CLI、GitHub Copilot 未安装，仅静态检查。各工具的入口、官方参考和用法见[跨工具说明](../../../.agents/README.md)。后续更改预设名称时同步验证角色，业务下一步仍为连续章节材料试验。
