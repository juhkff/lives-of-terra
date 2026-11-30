# 档案与语音 JSON 字段级原文定位

- 状态：代码、样本与全量验收通过，已归档；文档终检结果见验证记录
- 创建日期：2026-11-30
- 更新日期：2026-11-30
- 依据：[设计方案](../../design.md)、[原文记录验收](../completed/2026-11-30-raw-records.md)

## 目标与范围

将档案和语音来源补入原文库，证据地址绑定固定源文件版本与 JSON Pointer，并能返回原始字节中的字段值、解码值和上下文。不作人物归一、条件解释或语义采信。

本轮覆盖 `zh_CN/gamedata/excel/handbook_info_table.json`、`charword_table.json` 及旧结构 `handbook_table.json`。初读发现旧结构存在与新表相似但措辞不同的语音，不擅自去重或合并，两份来源分别保留。每份 JSON 的全部值节点都可定位，包括标题、正文、解锁条件、null、空字符串和容器；查询字段不要求重读源 checkout。

复用现有快照、文件原始字节及物理行表，增加带解析版本的 JSON 文档/节点索引。剧情导入和查询接口继续可用；剧情全量验收限定为 story txt，以免新增 JSON 被误判为多余文件。

## 验收条件

- [x] 地址由固定版本 file_id 与规范 JSON Pointer 组成；处理索引保存解析版本，重复运行稳定。
- [x] 指针支持对象空键、`~` 与 `/` 转义以及数组位置；所有节点均有准确的半开原始字节区间。
- [x] 查询直接从库存原始字节返回字段字面值和解码值，保留转义、多行、空白、null、条件和相邻上下文。
- [x] 样本覆盖三份来源、档案多段 stories、语音解锁条件和旧新措辞差异；逐地址核对源文。
- [x] JSON 非法、重复键、非法指针、变动源文件等明确失败，失败文件不留下半份记录；旧引用与剧情接口可用。
- [x] 小样本验收通过后才执行完整三文件导入；核对所有索引节点、源字节和数据库完整性。
- [x] 更新命令、进度、实现限制及实际验证记录，归档计划。

## 实施步骤

- [x] 读取当前实现、设计及三种实际源结构。
- [x] 完成结构体检并确定样本与地址约定。
- [x] 实现无损 JSON 字段定位、追加式导入及查询。
- [x] 用临时库验证真实样本和失败边界。
- [x] 样本通过后持久化全量导入并独立核对。
- [x] 复查最终差异、更新文档并归档。

## 问题与决定

三种来源都作为独立原文保存；游戏角色 ID 仅是源键，不当作 person_id。档案标题和解锁字段同样可回查，不将解锁时间当作剧情时间。当前不做去重或指定哪个表的措辞更权威。

JSON Pointer 采用 RFC 6901 的字符串表示：空串表示根，`~0` 表示 `~`，`~1` 表示 `/`。数组位置仅在固定文件版本内稳定；新源版本使用新 file_id，旧引用不自动迁移。拒绝重复对象键，避免一条指针对应多个值。

真实三表的 stories 数组全部只有 1 项；多档案块不等于多项 stories。真实样本验证阿米娅同标题、不同 patch 条件的并存档案；真正多项 stories、空对象和特殊对象键通过 fixture 验证，不冒充真实语料覆盖。

JSON 索引是可重建的解析结果，使用 `json-pointer-v1` 标识；固定文件版本＋Pointer 是原文地址，field_id 另外绑定解析版本。`json_document` 记录完整节点数，`json_field` 可以先追加少量样本地址再补齐；已索引数量与完整数量分别报告，部分索引不视为全量完成。

### 固定源结构体检

独立只读体检用标准库 JSON 递归与栈遍历得到一致结果，无重复对象键。节点计数包括根、对象、数组及全部标量，不另计对象键；字符串字符数包含 ID、配置、标题与正文，不能等同可抽取正文规模。

| 文件 | 字节数 | 全值节点数 | 字符串数 | null 数 | 字符串字符数 |
|---|---:|---:|---:|---:|---:|
| handbook_info_table.json | 5,949,625 | 66,944 | 37,496 | 5,364 | 1,444,767 |
| charword_table.json | 11,407,018 | 291,790 | 209,755 | 10,338 | 2,801,783 |
| handbook_table.json | 13,654 | 327 | 114 | 17 | 1,634 |
| 合计 | 17,370,297 | 359,061 | 247,365 | 15,719 | 4,248,184 |

- 档案表 6 个顶层分支：handbookDict 59,336 节点、npcDict 241、teamMissionList 131、handbookDisplayConditionList 17、handbookStageData 6,637、handbookStageTime 581，加根为 66,944。448 个 handbookDict 条目含 443 个 char 前缀及 5 个 npc 前缀。正文 storyText 为 3,826 段；handbookStageData 另有 316 段 description、40,179 字符，混有玩法教程与标记，不在原文层筛除。
- 语音表 15 个顶层分支：charWords 276,538 节点、charExtraWords 316、voiceLangDict 13,205、defaultLangType 1、newTagList 7、voiceLangTypeDict 34、voiceLangGroupTypeDict 30、charDefaultTypeDict 446、startTimeWithTypeDict 1,113、displayGroupTypeList 6、displayTypeList 11、playVoiceRange 1、fesVoiceData 25、fesVoiceWeight 13、extraVoiceConfigData 43，加根为 291,790。charWords 有 18,636 段 voiceText；charExtraWords 另有 63 段、1,713 字符，结构不同，不能遗漏；CV 姓名和语言显示名也保留原文位置。
- 旧表仅 char_102_texas，一组 16 项 infoTextAudio 和 16 项 storyTextAudio，后者 11 段 storyText、5 个 null。16 条旧新语音按源 ID 对照有 13 条措辞不同、3 条相同；旧条件阈值和编码也不同，不作权威选择或去重。
- 阿米娅同标题档案含“三年／142cm”和“四年／150cm”，patchIdList 不同；两个 PATCH 条目绑定 char_1001_amiya2、char_1037_amiya3。凯尔希一项 unLockType=DIRECT、showType=STAGE、showParam=st_15-03，解锁与显示是不同字段。语音有 2,037 条 wordKey 与 charId 不同，不由此机械归一人物。
- 所有来源条件保持字面值。静态 unLockorNot=true 不表示玩家实际解锁，关卡、好感、精英阶段及发布窗口不当作剧情发生时间。handbookAvgList 中有 3 组 avgList 长度 2，与 stories 全长 1 区分。

三表 SHA256 按上表顺序分别为 `30d91bc928704603f8b4b244708eff70943bb926285952ff6b45edba12cacc7e`、`b665dc2f1b768e3fa8322ac75a898b9264ddfcf38517b8ba77735ef1b888f40b`、`fad1f19055c833a48aec4b13eb885da3870bb200c308d27ea2752725d0cfbf18`。

## 验证记录

已实际读取三表结构与样本上下文。无损定位工具 11 项 fixture 通过；独立对照三表全部 359,061 个节点的类型、Pointer 解析值与字节片段解码值一致。解析时间分别 0.783s / 3.367s / 0.004s；这是只读源解析，不是持久导入验收。结构化导入/查询 10 项 fixture 通过（0.133s），覆盖样本补齐、旧引用保留、逐文件回滚、追加保护、原剧情接口共存与剧情验收范围。

解析支持边界：递归深度及整数位数受 Python 限制；拒绝孤立 surrogate 和解码为非有限浮点的数值（如语法合法的 1e999），明确报错，不无声转换或丢弃。固定三表均通过；这不是所有未来 JSON 的兼容承诺。

### 真实样本与持久全量

以下命令在仓库根目录实际运行。真实样本使用临时 SQLite：三表共 18 个精确 Pointer，逐地址对照标准库加载的源值、原始字节片段和相邻行上下文，并验证重复导入；1 项测试通过，18.547s。在这项通过后才执行持久全量导入。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=error::ResourceWarning PYTHONPATH=pipeline python3 -m unittest discover -s tests -p test_structured_samples.py -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=pipeline python3 -m lot.structured ingest --source data/source/ArknightsGameData --metadata data/source/fetch_meta.json --db data/records/raw.sqlite3 --all
```

全量返回三文件全部 complete=true，新增字段 66,944 / 291,790 / 327，共 359,061。存入已有剧情原文库，同一快照 `snapshot_d902a7fb4b2a415704f1b9b68170cb6082070c98b868bc4c87a62dc015a9ac66`，源提交 `7e560050b03c34661db1d322d008733072352b2a`。field_id 绑定 file_id、json-pointer-v1 和 Pointer。三文件 file_id 依次为：

- `file_a3fb083b3ef99c08bb1cb8eac7c6388b84bdd754b6007643fe416d9d1731a374`
- `file_a8527c5eebdf5f7c3138198843728983eb318a2aa788f1015dc2a29f8ec76d22`
- `file_be8af264d848d24f36fde0a270dfe725aeea7fee7cd990c4434eb8330ade5dcc`

实际 CLI 查询 `/handbookDict/char_002_amiya/storyTextAudio/4/stories/0/unLockParam` 返回 `char_1001_amiya2`，字节区间 `[563473,563491)`、源行 11357，同时回传 PATCH 条件的相邻行和父 Pointer；具体可复用命令见 [项目入口](../../../README.md)。所有 18 个样本地址及其核对值见 `tests/test_structured_samples.py`。

### 最终回归与全量核对

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=error::ResourceWarning PYTHONPATH=pipeline python3 -m unittest discover -s tests -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=pipeline python3 -m lot.audit_structured --source data/source/ArknightsGameData --metadata data/source/fetch_meta.json --db data/records/raw.sqlite3
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=pipeline python3 -m lot.audit_raw --source data/source/ArknightsGameData --metadata data/source/fetch_meta.json --db data/records/raw.sqlite3
```

- 全部 82 项测试通过，28.244s，无跳过或资源警告。构成：原有 42 项＋JSON 无损定位 11 项＋结构化导入查询 10 项＋真实字段样本 1 项＋结构化审计 18 项。
- 只读结构化核对通过，37.569s：17,370,297 bytes，408,583 物理行，359,061 值节点；分表物理行 83,891 / 324,265 / 427。标准库 json.loads 独立遍历核对 Pointer、类型、值和全覆盖；全部字节边界另外复用 parse_fields 核对，输出明确注明复用，不宣称有第二个独立边界解析器。
- 新增 JSON 后的剧情全量复验通过，23.265s：5,893 文件、68,748,339 bytes、1,164,412 物理行、381,055 显示名出现。两类验收都通过 SQLite integrity_check 和 foreign_key_check。
- 上述三项检查并行运行，时间受并发影响，不作单独性能基线。没有调用模型、API 或产生模型费用；未测单独持久导入耗时。

结构化审计还覆盖源/库存字节、元数据来源、node_count、字段类型和位置、物理行与外键损坏的明确失败；即使错误位置恰有相同值也拒绝。样本索引未补齐时不通过全量核对。所有查询和审计不要求修改源文件。

### 文档终检与差异复查

归档后检查 30 个项目文本文件、14 份 Markdown 的 75 条本地链接、15 份 Python 语法，全部通过；无尾随空白或缺末尾换行。旧 active 计划路径已移除，入口、进度、索引与 ADR 均指向归档记录。`git diff --check` 通过，源语料、元数据与原文库均被忽略，`git ls-files -- data/` 为空。复查了新增定位、导入/查询、审计实现及测试和文档更新；未覆盖既有未提交工作。

## 交接

本阶段未做人名归一、断言提取或权威选择。下一步制定确定性紧凑文本及原文映射的小样本计划，验证剧情命令、分支、显示名和结构化条件的保留规则。已有剧情与新增字段地址可作为回溯基准。实现与验收保留已有未提交改动；原始源和本地库不纳入 Git，当前没有提交或推送。
