# 方舟人物列传 · Lives of Terra

为《明日方舟》中受到重点刻画的人物编写可逐句查证的列传：从固定版本的原始语料提取事实，再组织事件、时间线和关系，最终生成静态阅读网站。

项目坚持 **可溯源、可人工校正、碎片化＋汇总**。固定版本语料、剧情行级记录和三份档案/语音 JSON 的字段地址已全量验收。阅读稿校正和人物归属均有小样本。全量剧情自动体检、导出与审计，以及后续语义抽取和站点计划见 [项目进度](docs/progress.md)。

## 从哪里开始

| 目的 | 入口 |
|---|---|
| 了解全部文档 | [文档索引](docs/README.md) |
| 让 AI 接手工作 | [AI 协作约定](AGENTS.md) |
| 更换 AI 工具或电脑 | [任务预设和接手指令](.agents/README.md) · [数据恢复](docs/workspace-recovery.md) |
| 查看已确认的设计与约束 | [设计方案](docs/design.md) |
| 查看实际进度和下一步 | [项目进度](docs/progress.md) |
| 了解计划、实现、验证和交接方式 | [开发流程](docs/development.md) |

## 开发方式

采用轻量的文档驱动 AI 开发：**读取上下文 → 明确任务与验收 → 实现 → 验证与复查 → 更新进度和交接**。非简单任务在仓库里保存计划，重要决策记录原因，跨会话靠文档恢复上下文。

可在本机编辑页打开人物样本，查看对白上下文并更正单处署名。[人物归属小样本](docs/person-mapping.md)

逐段模型识别可排程、续跑、查询证据和比较新旧原文快照。[逐段认人存档](docs/scene-memory.md)

技术方向为 Python＋SQLite 的离线流水线，以及 Astro＋少量 React 岛的静态站点，按数据层自下而上实施，每阶段先样本再全量。

原始语料固定为 `Kengxxiao/ArknightsGameData` 的提交 `7e560050b03c34661db1d322d008733072352b2a`，取数与验收见 [语料恢复记录](docs/plans/completed/2026-11-30-source-recovery.md)。

## 当前可用命令

在仓库根目录运行，使用 Python 标准库与 Git，无第三方依赖。源校验命令不会下载或修改源文件；原始数据须先按任务计划获取。

```bash
# 只读检查协作文件、可用工具与本地数据。加 --require-raw 要求找到固定快照
PYTHONPATH=pipeline python3 -B -m lot.workspace check

# 本地测试，不联网；源缺失跳过真实语料样本，缺少 Node 跳过编辑器 JS 行为测试
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=pipeline python3 -m unittest discover -s tests -v

# 固定源完整校验，通过后新建元数据；已有输出会拒绝覆盖
PYTHONPATH=pipeline python3 -m lot.source --source data/source/ArknightsGameData --output data/source/fetch_meta.json

# 再次只校验，不写元数据
PYTHONPATH=pipeline python3 -m lot.source --source data/source/ArknightsGameData
```

原文导入先用小样本验证，再扩展到全部剧情 txt：

```bash
# 样本导入；--path 可重复指定
PYTHONPATH=pipeline python3 -m lot.raw ingest --source data/source/ArknightsGameData --metadata data/source/fetch_meta.json --db data/records/raw.sqlite3 --path zh_CN/gamedata/story/obt/main/level_main_00-01_beg.txt

# 样本验收后全量导入；保留所有 txt，包含辅助分析报告，原文层不作语义筛选
PYTHONPATH=pipeline python3 -m lot.raw ingest --source data/source/ArknightsGameData --metadata data/source/fetch_meta.json --db data/records/raw.sqlite3 --all

# 查询主线样本原始第 9–10 行；file-id 也会在导入结果中返回
PYTHONPATH=pipeline python3 -m lot.raw lines --db data/records/raw.sqlite3 --file-id file_5862befaced1cbded6ce0d092f77f5a9789467ccdbcd61b535a40ccf735ec7c9 --start 9 --end 10

# 只读全量验收：逐文件字节、所有行区间及显示名索引，另查数据库完整性
PYTHONPATH=pipeline python3 -m lot.audit_raw --source data/source/ArknightsGameData --metadata data/source/fetch_meta.json --db data/records/raw.sqlite3
```

原文库保存源版本、文件原始字节、物理行区间及原始显示名出现位置；记录仅追加，重复导入复用稳定 ID。文件逐个原子提交，批次失败会保留此前已提交文件并报告位置。显示名只表示原文标签，不构成人物身份判断。原始源、取数元数据和本地数据库遵守忽略规则，不进入本项目 Git 跟踪。

档案与语音使用同一原文库，以固定文件版本＋JSON Pointer 定位值：

```bash
# 小样本索引，仅追加所选精确 Pointer；--path 与 --pointer 均可重复
PYTHONPATH=pipeline python3 -m lot.structured ingest --source data/source/ArknightsGameData --metadata data/source/fetch_meta.json --db data/records/raw.sqlite3 --path zh_CN/gamedata/excel/handbook_info_table.json --pointer /handbookDict/char_002_amiya/storyTextAudio/4/stories/0/unLockParam

# 样本验收后补齐三表全部值节点（含根、容器、标题、空值和条件）
PYTHONPATH=pipeline python3 -m lot.structured ingest --source data/source/ArknightsGameData --metadata data/source/fetch_meta.json --db data/records/raw.sqlite3 --all

# 从库存字节查询 PATCH 条件及原始上下文；file-id 由导入结果返回
PYTHONPATH=pipeline python3 -m lot.structured field --db data/records/raw.sqlite3 --file-id file_a3fb083b3ef99c08bb1cb8eac7c6388b84bdd754b6007643fe416d9d1731a374 --pointer /handbookDict/char_002_amiya/storyTextAudio/4/stories/0/unLockParam --context-lines 2

# 只读全量核对三表：源字节、字段全覆盖/值/类型/区间、物理行及数据库完整性
PYTHONPATH=pipeline python3 -m lot.audit_structured --source data/source/ArknightsGameData --metadata data/source/fetch_meta.json --db data/records/raw.sqlite3
```

字段查询返回原始字面值、解码值、JSON 类型、字节与行位置、父 Pointer 及相邻原始行，查询不依赖源 checkout。解析索引绑定 `json-pointer-v1`；样本索引与完整索引分开报告，重复导入可幂等补齐。旧新表的措辞、标题及条件分别保留，不由源 ID 合并人物。Pointer 的空串表示根，`~0`/`~1` 表示 `~`/`/`。

规模、样本、测试与限制见 [剧情原文验收](docs/plans/completed/2026-11-30-raw-records.md) 及 [档案/语音字段验收](docs/plans/completed/2026-11-30-structured-records.md)。

固定样本的确定性阅读稿，从已经导入的原文库只读生成：

```bash
# 新输出目录须不存在；生成 samples.json、reading.md、comparison.html
PYTHONPATH=pipeline python3 -m lot.compact_samples --db data/records/raw.sqlite3 --output data/derived/compact-samples-new
```

HTML 左侧显示阅读内容，右侧展开原文、规则和位置；勾选可显示默认隐藏的折叠演出。JSON 保存完整片段与来源映射，Markdown 提供带原始行号的阅读稿。档案和语音保留完整父容器，并分别显示正文、条件/源标识、原始标题及其他元数据；旧新措辞独立呈现。产物存放于忽略的 `data/derived/`，可由原文库重建。

开发期转换标识保持 `compact-sample-v1`，具体规则实现绑定代码 SHA256。支持四键 `charslot` 资源提示、完整非转义字幕，以及核定形式的连续对白、弹窗和画面文字。陌生语法保留整行并告警，资源 ID、原始显示名和分支引用保留字面值。该入口用于固定小样本，初版验收见 [阅读稿小样本记录](docs/plans/completed/2026-12-02-compact-samples.md)，规则与全量检查入口见 [剧情转换说明](docs/corpus-reading.md)。语义抽取另行验收。

全量剧情自动输入另有只读入口，输出目录须不存在：

```bash
PYTHONPATH=pipeline python3 -m lot.compact_corpus scan --db data/records/raw.sqlite3 --output data/derived/corpus-scan-new
PYTHONPATH=pipeline python3 -m lot.compact_corpus export --db data/records/raw.sqlite3 --output data/derived/corpus-export-new
PYTHONPATH=pipeline python3 -m lot.compact_corpus audit --db data/records/raw.sqlite3 --output data/derived/corpus-export-new
```

省略 `--path` 时须覆盖库存全部 5,893 份 txt。产物包含逐文件/未知语法/分支标记清单、带原始位置的逐篇 JSON 及最后发布的完成清单。两份辅助分析报告单独标记；未知语法原样保留，自动底稿未叠加展示校正，未执行分支，不表示已审核事实或可直接进行可靠语义抽取。质量边界、难例与完整命令见 [剧情转换说明](docs/corpus-reading.md)。

按人物或事件查阅[共享材料样本](docs/plans/completed/2026-12-18-material-views.md)。两种查询共用原文和修订记录，返回 JSON。`--list` 可列出样本编号与名称，`--history hatred` 可查看指定材料的历史和影响范围。

```bash
PYTHONPATH=pipeline python3 -m lot.materials --db data/records/raw.sqlite3 --sample tests/fixtures/material_views.json --person 陈
PYTHONPATH=pipeline python3 -m lot.materials --db data/records/raw.sqlite3 --sample tests/fixtures/material_views.json --event naming
```

[长场景对话样本](docs/plans/completed/2026-12-18-material-context.md)支持按费斯特、阿米娅的预设问题查阅。去掉 `--focus` 可查看扩展材料。原署名和身份存疑原因随材料返回。

```bash
PYTHONPATH=pipeline python3 -m lot.materials --db data/records/raw.sqlite3 --sample tests/fixtures/material_context.json --person 费斯特 --focus
```

[费斯特的两份选材](docs/plans/completed/2026-12-18-material-topics.md)共用一份对话材料。`identity` 查辨认队友的经过，`loss` 查如何面对失去队友。更正或撤回后需重新核对的记录列在 `pending`。

```bash
PYTHONPATH=pipeline python3 -m lot.materials --db data/records/raw.sqlite3 --sample tests/fixtures/material_topics.json --topic loss
```

[维娜的材料样本](tests/fixtures/material_person_views.json)支持按人物筛选。`--view` 可选 `本人言行`、`他人提及`、`共同事件`、`关联经历`。省略它会列出该人物的全部材料，每条只出现一次。`view_counts` 统计各入口的材料数，`view_reasons` 说明归类理由。旧版样本仍用原有查询。

```bash
PYTHONPATH=pipeline python3 -B -m lot.materials --db data/records/raw.sqlite3 --sample tests/fixtures/material_person_views.json --person 维娜 --view 他人提及
```

[角色核查](docs/plans/completed/2026-12-18-material-mentions.md)用于区分当前说话的人和回忆中的参与者。下例把已确认的称呼、目标行号和原文片段组装成模型输入。命令在本机运行，不调用模型。回复检查见[材料技能](.agents/skills/terra-material-trial/SKILL.md)。

```bash
echo '{"person":"乙","targets":[8],"source":"6 [name=\"甲\"]说起乙……\n8 [name=\"甲\"]她赢了。"}' | PYTHONPATH=pipeline python3 -B -m lot.workspace render roles
```

[从完整文件找待核行](docs/plans/completed/2026-12-18-role-targets.md)限定第十章 `level_main_10-*`。下例用本场已核称呼命中署名或对白，前后各扩 4 条署名对白，保留整篇上下文。去掉 `--payload` 和管道后可查文件版本、命中词和候选行。无命中时 `--payload` 报错，仍需查找未点名的经历。

```bash
PYTHONPATH=pipeline python3 -B -m lot.role_targets --db data/records/raw.sqlite3 --stage 01_beg --name 维娜 --name 推进之王 --radius 4 --payload | PYTHONPATH=pipeline python3 -B -m lot.workspace render roles-v2
```

[跨场景检索试验](docs/plans/completed/2026-12-18-material-links.md)限定主线第十章 28 个文件。下例查找「磐蟹」及前后各 25 行，在命中文件内补查「老比尔」。可加 `--near-only`，只展示两词曾相距不超过 25 行的文件中的片段，仍保留这些文件里较远的回应。命令返回带文件版本、行号的原文片段，未判定人物身份或情节关联。

```bash
PYTHONPATH=pipeline python3 -B -m lot.material_windows --db data/records/raw.sqlite3 --term 磐蟹 --radius 25 --follow 老比尔
```

人工校正的正常入口是深色对话节点页：按篇章平铺阅读，点选一段后展开修改、原文与历史；生效人工校正用提示色标出，恢复原文后取消。启动本机编辑服务后，打开命令输出的地址：

```bash
PYTHONPATH=pipeline python3 -m lot.node_editor --db data/records/raw.sqlite3 --ledger data/records/corrections.sqlite3 --port 8765
```

保存直接追加到独立账本，恢复原文也保留历史。校正台提供「剧情文本」和「发言复核」两个入口。发言复核在同一列表显示署名样本和场景中待复核的发言。完整启动方式见 [本机校正台](docs/editor-workflows.md)，文本操作见 [人工校正使用说明](docs/human-corrections.md)。

维护人员仍可生成离线工作页、对照报告、依赖清单以及备份包：

```bash
# 初次生成或重建；两个新输出目录都必须不存在
PYTHONPATH=pipeline python3 -m lot.correction_report --db data/records/raw.sqlite3 --ledger data/records/corrections.sqlite3 --output data/derived/correction-workbench-new

# 浏览器导出包后，填入实际下载路径，校验并正式入库
PYTHONPATH=pipeline python3 -m lot.corrections import --db data/records/corrections.sqlite3 --input /absolute/path/to/corrections.json
PYTHONPATH=pipeline python3 -m lot.correction_report --db data/records/raw.sqlite3 --ledger data/records/corrections.sqlite3 --output data/derived/corrected-reading-new

# 查看过期报告与受影响范围；备份校正时使用 export --output 新文件
PYTHONPATH=pipeline python3 -m lot.corrections status --db data/records/corrections.sqlite3
```

这些离线包命令用于备份、迁移与诊断，不是日常编辑的必要步骤。当前条件源值不可改写，尚未登记的新基准变化和完整范围消失不能自动感知。底层闭环的历史证据见 [校正验收记录](docs/plans/completed/2026-12-02-human-corrections.md)，直接保存另见 [节点编辑验收](docs/plans/completed/2026-12-04-node-editor.md)。
