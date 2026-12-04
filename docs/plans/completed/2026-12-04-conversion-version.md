# 开发期转换编号保持 v1

- 状态：已完成
- 创建日期：2026-12-04
- 关联设计：[原文身份与处理版本](../../design.md#3-原文身份与处理版本)

## 目标与范围

按用户反馈，开发期继续使用已有 `compact-sample-v1`，规则迭代由代码 SHA256 区分，不因增加槽位/字幕支持升为 v2。保持现有转换行为、证据地址和旧校正失配检查。保留全部已有工作区变更；历史产物按原标识和代码保留，不改写既有清单或账本，不重启节点服务。

## 验收条件与步骤

- [x] 核对版本、金标选择及现有代码基准绑定。
- [x] 恢复 v1 标识，将三条历史金标预期绑定实际旧代码 SHA256，当前精确预期不变。
- [x] 当前回归、旧代码金标回放及相同版本下代码变更的校正失配检查通过。
- [x] 新基准的小样本导出、审计、重复生成通过，语法结果与上一轮逐段一致。
- [x] 同步当前规范、入口和进度，区分历史全量验收与本轮小样本验证，复查差异及文档链接。

## 问题与决定

版本标识用于开发期的转换约定；代码 SHA256 已能识别实现变化，并参与导出审计和人工校正基准比较。旧金标不能仅按 v1/v2 选择，改为当前预期加按旧代码 SHA 绑定的历史预期。历史全量报告仍保留当时的 v2 标签与代码哈希，不能就地改名冒充重建。

## 验证记录

全部产物位于忽略目录 `data/derived/conversion-v1-2026-12-04/`，汇总为 `acceptance.json`。

1. 修改前保存四个处理模块至 `prior-code/`，其中 `compact.py` SHA256 为 `3a160a2a2f52db7ff9806ca1ee7a251cdfea025485c736f681438033051dab05`。当前模块仅恢复版本常量并增加编号注释，语法规则不改；新 SHA256 为 `ba1ca967ae8b1a134dacf324fcb3f4f690459effa03dad25b3e7e19e9342c3ca`。
2. `PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=error::ResourceWarning PYTHONPATH=pipeline python3 -m unittest discover -s tests -v`：244 项通过，测试计时 26.839 秒、子进程总耗时 27.447 秒，无跳过或资源警告；详见 `regression.log`。其中原有校正测试覆盖标识不变、仅代码哈希变化时进入 needs_review 且无展示覆盖。
3. 使用 importlib 分别加载初版 `baseline-code/compact.py`（SHA256 `b99317f80bd75f2d672536aa31c292df19d43af37bb4d96f3dfd888604bb9e39`）与修改前 `prior-code/compact.py`，替换当前金标测试模块的 compact 引用后运行 `CompactCorpusGoldTests`。两轮各两项通过，记录为 `initial-v1-gold.log`、`prior-playback-label-gold.log`。三条历史预期只由初版代码哈希选中，当前预期与上一轮演出规则相同。
4. 从 `playback_gold.json` 取得 22 个路径，用 `compact_corpus.export_corpus` 导出 `sample/`，再用 `compact_corpus.audit` 核对。985,143 原始字节、17,200 片段、1,239 unknown、263 控制前缀，subset 审计通过。与上一轮全量目录对应 22 篇的完整 JSON 对照，仅顶层 version 变化，其余字段完全相同。
5. 再次导出 `sample-repeat/`，含清单共 28 个文件逐字节一致。用当前代码审计初版同为 v1 的历史全量目录时，按预期在清单阶段拒绝并返回 `manifest code_sha256 不符`；没有将旧代码输出误认成当前结果。
6. 原文库 SHA256 仍为 `badc63e44a4d29122a8da351195c2594c8cb37176107b148321d3627df309925`，正式账本前后零条且记录完全一致。未重启节点服务、未重新全量导出、未改写历史产物；未提交、推送或发布。
7. 文档链接、Python/JSON 语法、当前代码绑定、历史预期及最终差异核对通过。历史演出金标 `playback_gold.json` 的 SHA256 不变。

## 交接

当前实现保持 `compact-sample-v1`，开发期日常迭代通过代码哈希追踪；说明已同步设计、入口、进度与转换指南。最近一次全量审计仍属于上一轮的历史代码基准；后续实际需要新的全量输入时，用当前代码导出到新目录，不能就地修改旧清单。下一步语料研究仍见项目进度，本轮无新增阻塞。
