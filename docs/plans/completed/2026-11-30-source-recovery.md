# 恢复固定版本原始语料

- 状态：已完成
- 创建日期：2026-11-30
- 更新日期：2026-11-30
- 依据：[设计方案](../../design.md)、[当前进度](../../progress.md)、[历史取数记录](../../archive/handoff-2026-11-30.md)

## 目标与范围

恢复主源的固定版本，形成可核对的本地原始语料和取数元数据，为原文记录阶段提供输入。本任务完成后进入原文版本与行号记录阶段。

- 上游：`https://github.com/Kengxxiao/ArknightsGameData`
- 提交：`7e560050b03c34661db1d322d008733072352b2a`
- 历史提交时间：`2026-11-16T16:02:03+08:00`
- 数据版本：`Stream://torappu-data/v079/rel79.0`
- 子目录：`zh_CN/gamedata/excel`、`zh_CN/gamedata/story`、`zh_CN/gamedata/art`
- 本地目标：`data/source/ArknightsGameData/` 与 `data/source/fetch_meta.json`，均遵守忽略规则。

## 验收条件

- [x] 本地源提交与固定 SHA 一致，未用上游最新提交替代。
- [x] 稀疏取数目录及文件清单可检查，语料保持原样。
- [x] 核对版本文件及历史规模：excel 59 文件；story 5,894 文件，其中 txt 5,893 个；art 5 文件。解释差异及计数范围。
- [x] 核对历史结构统计：`story_review_table` 491 条、`handbookDict` 448 人、`charWords` 18,636 条、`character_table` 1,437 条。
- [x] 新取数元数据含仓库、实际提交、提交时间、数据版本、当前取数时间、稀疏目录、文件总数和明确的计数口径；不复用旧的 `fetched_at`。
- [x] 原始数据未进入本项目 Git 跟踪；进度和本任务的验证记录已更新。

## 实施步骤

- [x] 检查本地目标是否已有内容，保留已有材料。
- [x] 稀疏获取主源并固定到指定提交；历史浅克隆若缺少该提交，明确获取该 SHA。
- [x] 校验文件清单、版本、数量和结构统计，调查差异。
- [x] 写入新取数元数据，复查工作区和忽略规则。
- [x] 记录实际操作与结果，完成阶段交接。

## 问题与决定

历史总文件数 **5,961** 与三目录分项 **5,958**（59＋5,894＋5）均已复现。额外 3 个路径为 `README.md`、`zh_CN/gamedata/buff_table.json`、`zh_CN/resource_manifest_idx.json`。Git cone 稀疏模式同时保留根目录及选中目录祖先层级的文件，故完整 checkout 比选定三目录多 3 个文件。没有修改源来凑数；metadata 分别记录 files、selected_files 和 extra_files。

本次复验了源版本、文件清单、目录及四项关键表规模；历史关于压缩率、场景和说话人命中率的语义体检未重跑，不作为本轮结果。

## 验证记录

2026-11-30：检查目标目录为空后，执行 `git init`，设置固定 origin、promisor 和 blob:none filter，使用 `git sparse-checkout set` 设置上述三目录，再 `git fetch --depth 1 --filter=blob:none origin 7e560050b03c34661db1d322d008733072352b2a`。指定提交已进入 FETCH_HEAD；首次命令在后续 checkout 前后长时间没有新数据，因此停止该任务，保留已下载对象。

重试 `git -c http.version=HTTP/1.1 -c http.lowSpeedLimit=1024 -c http.lowSpeedTime=60 -C data/source/ArknightsGameData checkout --progress --detach FETCH_HEAD` 成功，exit 0，实际更新 5,961 个文件，HEAD 为指定提交。

已实现 [源校验工具](../../../pipeline/lot/source.py)；运行 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=pipeline python3 -m unittest discover -s tests -v`，16 tests，1.062s，OK。包含原始字节哈希、实际 sparse 文件、缺失或变动源、错误版本/结构/计数、隐藏修改、metadata 不覆盖等校验。复查时修复了版本文件实际为三行的问题：首行识别数据版本，元数据保留完整版本文件。

真实校验执行：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=pipeline python3 -m lot.source --source data/source/ArknightsGameData --output data/source/fetch_meta.json
```

exit 0。实际提交及提交时间与目标一致；数据版本首行与完整三行内容一致；目录计数为 59 / 5,894（txt 5,893）/ 5，四项表计数为 491 / 448 / 18,636 / 1,437。5,961 份实际文件的 SHA256 和 Git HEAD blob 校验通过，完整 inventory 写入 metadata。本轮 fetched_at 为 `2026-11-30T09:52:47.692691+00:00`（北京时间 17:52:47），明确表示校验通过时间，不冒充网络下载完成的精确时刻。

`git check-ignore` 确认原始 checkout 和 metadata 被忽略，项目 `git status --short` 无原始数据条目。未提交、未推送。

## 交接

本阶段已验收归档。后续 [原文记录与验收](2026-11-30-raw-records.md) 使用固定 checkout 和新 metadata。后续只验不写可省略校验命令的 --output；新校验记录应使用新输出名，保留已有 metadata。
