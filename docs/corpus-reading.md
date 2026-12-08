# 剧情转换与全量阅读输入

本页面向语料处理与维护。当前节点编辑页仍使用已验收的小样本；以下命令生成内部自动阅读底稿，不会扩充页面，也不会改动原文或正式人工校正记录。

## 入口与产物

在仓库根目录运行，输出目录必须是尚不存在的新目录：

```bash
# 只读体检；不生成逐篇阅读输入。
PYTHONPATH=pipeline python3 -m lot.compact_corpus scan \
  --db data/records/raw.sqlite3 --output data/derived/corpus-scan-new

# 生成自动阅读输入及完成清单。
PYTHONPATH=pipeline python3 -m lot.compact_corpus export \
  --db data/records/raw.sqlite3 --output data/derived/corpus-export-new

# 核对已有导出，不修改产物。
PYTHONPATH=pipeline python3 -m lot.compact_corpus audit \
  --db data/records/raw.sqlite3 --output data/derived/corpus-export-new
```

省略 `--path` 时必须覆盖固定源 inventory 的全部 5,893 份 txt，库中缺文件会失败。体检与导出支持重复 `--path` 选取样本，报告会明确标为 subset；样本成功不能当作全量成功。

体检写入四份材料：

- `summary.json`：来源、代码哈希、分类及问题计数、有界代表位置。
- `files.jsonl`：逐文件统计和原文哈希。
- `issues.jsonl`：每条未知语法的原文、原因、文件、行与字节位置。
- `controls.jsonl`：Decision / Predicate 原始前缀、属性、顺序和解析异常；没有执行分支。

导出另含 `stories/<file_id>.json`、`index.jsonl` 和 `manifest.json`。逐篇文件保存原文片段、转换文本、全部属性、警告、原始位置及待核状态。只有最后原子发布的 `manifest.json` 表示导出完成；失败目录保留供排查，不能复用或冒充完整输入。清单包含精确文件集合与哈希，审计拒绝遗漏、额外文件和重算外层哈希后的证据篡改。

## 来源与质量边界

固定源为 `7e560050b03c34661db1d322d008733072352b2a`。全部 txt 不等于全部纯剧情：已确认的两份 `avg_segment_report.txt` 是演出指令分析报告，标为 `auxiliary_report`，不作剧情事实输入；其余仅标为 `story_or_related_text`。不能凭文件名中的 `info` 或资源字符串继续推断性质。catalog 中的 `storyInfo` 引用没有匹配到已导入 txt，不能据引用数量宣称已有对应文件。

2026-12-04 初版 `compact-sample-v1` 体检覆盖 68,748,339 字节、1,164,412 行，将 268,881 行保留为 unknown，其中两份辅助报告贡献 111 行，其余相关文本贡献 268,770 行。该基线和旧处理代码保留，不能把历史数字混作新规则的验收结果。未知不表示文本被丢弃，也不表示这部分都可以安全折叠。

槽位/字幕扩展同范围重验后保留 71,960 unknown（约 6.18%，其中辅助报告 111 行），减少的 196,921 行仅由下述规则产生。该次历史产物当时标记为 `compact-playback-v2`；开发期现已统一回 `compact-sample-v1`，具体实现按代码 SHA256 区分。全部原文和地址不变，其他 967,491 行整个片段不变；unknown 减少不作为语义正确率或事实采信指标。

`command_counts` 是原始行首前缀统计，包含畸形输入和报告中的示例，不是经过确认的引擎语法表。`stats.reading_chars` 是核心转换文本字符数，不含对白署名前缀；不表示实际阅读稿长度、token 节约或语义准确率。

所有全量底稿明确标记 `automatic_only=true`、`human_corrections_applied=false`、`branches_executed=false`。分支引用没有被解释为故事执行树，显示名没有被归一为人物，辅助报告也没有被提升为事实来源。人工展示修订保留在自己的追加账本中，后续人物与事实阶段仍需分别验收采信与校正。

## 高频演出规则

当前规则从固定原文独立调查并冻结真实预期后，仅扩展以下形式：

- `Charslot` 的基础形式保留 `slot/name/focus/duration`。完整标签也可带已验证的 `posfrom/posto`、`afrom/ato`、`bstart/bend` 成对字段及单个 `block` 或 `isblock` 裸布尔值。坐标须为引号内的二维十进制。其余两对字段的值须落在 0 到 1 之间。资源与属性保留原始拼写和空格。
- `PlaySound`、`StopSound` 接受已核实的带引号频道和相应的音效属性。`CharacterAction` 按动作类型检查所需字段。全部通过扩展规则的标签均以演出提示展示所有属性，规则要求整行没有尾随内容。
- `Subtitle` 非空且带引号的 `text` 逐字作为正文，不解析富文本，也不根据邻行赋予署名。`hidelog=true`、`duration=0` 不授权删正文；空 text 与无 text 仅作演出 cue，不杜撰关闭/清除含义。支持的键为 `text/x/y/alignment/size/delay/width/multi/duration/hidelog/block/fadetime/afrom/ato`，全部原属性保留。
- 槽位和字幕遇到属性反斜杠、重复键、尾随正文、畸形标签或陌生键时，保留整行并告警。正文指令的独立规则见下节。

开发期转换标识保持 `compact-sample-v1`，规则变化由代码 SHA256 追踪。审计核对标识与具体代码哈希；同为 v1 也不能用不同代码基准的产物冒充当前结果。历史目录应配合保存的旧处理代码检查，不能只改历史清单版本冒充新产物。节点服务启动时缓存小样本，现有在线实例保持原缓存；重新启动后才采用新处理基准，旧人工修订需重新确认适用性。

`baseline-code/`、`prior-code/` 等旧代码目录只是本地验收快照，正常转换、节点服务和普通回归测试不会自动扫描、加载或切换到这些目录；仅在显式指定旧模块进行历史回放时读取。代码哈希用于比较基准，不会据此自动寻找旧实现。清理旧代码快照不会改变当前功能，但会失去相应的本地回放材料；源码历史与临时材料的保留方式见 [开发流程](development.md#5-决策与文档维护)。

## 正文指令核对

- `multiline` 采用同行尾随文字。若本行有带引号的非空 `name`，它就是本行的原始显示名。无 `name` 的尾文归为无署名文字。实见的 `end=true` 和裸正数 `delay` 保留为属性，空标签或陌生格式留待核对。
- 规范 `PopupDialog` 和 `Tutorial` 的同行尾文归为无署名文字，头像键保留为资源属性。遇到跨行属性，从已识别的指令首行开始，最多核对四个物理行。设置行转为演出提示，每行保留自身属性。结束括号后有文字时，逐字显示其尾文。纯续行符后紧接的普通正文保留自己的物理行和证据地址。重复键、缺少闭合和续行后空白等形态保留原文并在指令首行告警。
- `Dialog`、`Narration` 和 `AnimText` 只提取已核实属性组合后的尾文。前后空格和富文本保留。头像、名称和其他资源字段仍是字面属性，提取的尾文无署名。
- 规范 `Sticker` 标签中带引号的非空 `text` 逐字显示，富文本标记及字面 `\n`、`\t` 序列保持原样。其它反斜杠序列、重复键、陌生字段和无正文形式保留整行并告警。两个已知辅助报告的统计例子沿用原规则。

全库逐行回归对照独立语法识别结果和 2,385 条原文尾文的冻结摘要，同时核对普通正文、未知行与告警，以及已折叠或只作演出提示的行有无尾随内容。样本记录固定原文的行号、字节位置和字面内容摘要。见 [首轮正文难例](../tests/fixtures/story_text_gold.json) 和 [跨行及尾文难例](../tests/fixtures/story_followup_gold.json)。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=pipeline python3 -m unittest discover -s tests -p 'test_story_text_coverage.py' -v
```

## 难例与校正适用性

真实难例固定在 `tests/fixtures/compact_corpus_gold.json`，涵盖 13 个剧情案例与 4 个档案/语音案例，共 107 条人工指定的断言。预期来自先读原文的独立检查，包含出处、字节摘要和否定推论约束；没有从转换器输出回填答案。机械测试能核对文字、条件、地址和保守分类，不能自动证明语义解释正确。

新增演出金标 `tests/fixtures/playback_gold.json` 为 22 组、73 条逐段断言，含 213 行上下文，覆盖资源复用、空格、字幕正文与富文本、空值及异常。原难例中三条受规则扩展影响的断言保留当前精确预期，另在 `historical_expected_by_code_sha256` 绑定旧 `compact.py` 的精确历史预期；只有回放该代码时才选择历史值。预期不依赖 v1/v2 编号，文字和属性检查不放宽。

`lot.corpus_corrections.review(db, targets, assessed_scopes=...)` 提供只读的旧校正适用性检查。调用方必须为声明已完整检查的每个范围提供完整当前目标集。它区分未检查、目标消失、整个范围消失、来源或规则失配、冲突及正常适用，待核修订不产生展示覆盖。拆分或合并不会把旧文字自动复制到新节点。

这个辅助报告不会修改历史依赖登记，也没有让现有编辑页自动支持全量重分段。完整范围退役和新版本全量节点迁移仍需要后续接入；不能仅凭旧 `report_status` 推断未登记的新来源仍然有效。

## 本轮验收位置

旧版体检与底稿位于忽略目录 `data/derived/corpus-conversion-2026-12-04/`，235 项回归、旧版全量审计与重复验收见 [初版任务记录](plans/completed/2026-12-04-corpus-conversion.md)。

历史演出规则验收位于 `data/derived/playback-rules-2026-12-04/`。`full/` 保留当时标识和代码基准，`full-acceptance.json` 记录全量审计，`migration.json`、`changes.jsonl` 保存前后对照。`reproducibility.json` 记录两次生成共 5,899 文件逐字节一致及原文库哈希。`correction-migration.json` 为隔离校正迁移验证，`baseline-code/` 保存此前代码。该轮 244 项回归通过，具体耗时与限制见 [演出语法验收](plans/completed/2026-12-04-playback-rules.md)。

编号修正的产物单独保存于 `data/derived/conversion-v1-2026-12-04/`。其中 `prior-code/` 保留编号修正前的代码，供上述历史全量产物核对。该阶段恢复 v1 后全套 244 项通过，22 文件样本审计及重复生成通过，逐篇内容只更新了版本字段。详见 [开发期转换编号](plans/completed/2026-12-04-conversion-version.md)。

首轮全量正文核对位于 `data/derived/story-text-coverage-2026-12-07/`。`full/` 是当时的 v1 自动底稿，`baseline/` 来自旧提交 `13d4c9c`。逐行对照确认从未知行中提取出 7,776 条正文。

跨行教程与尾文复核位于 `data/derived/story-followups-2026-12-07/`。该处的 `remaining-review.json` 列出 9 组异常跨行教程及首行地址。

当前全量底稿位于 `data/derived/playback-endpoint-2026-12-07/full/`。该目录的 `issues.jsonl` 可按来源、指令和原因检索 31,631 条待核行。同级的 `remaining-playback.jsonl` 提供本轮四类指令的 2,146 条待核地址及尾随内容提示。

审计独立检查字节哈希、物理行、片段覆盖与对白全文，并重建问题清单与汇总。审计复用转换器的语法分类，另由全库回归检查独立语法和冻结摘要。
