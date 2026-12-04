# 高频演出语法的保守转换

- 状态：已完成
- 创建日期：2026-12-04
- 更新日期：2026-12-04
- 关联设计：[原文与处理版本](../../design.md#3-原文身份与处理版本)、[人工校正](../../design.md#7-人工校正与依赖更新)、[全量基线](../completed/2026-12-04-corpus-conversion.md)

后续编号约定已按用户反馈修正：开发期保持 `compact-sample-v1`，具体实现按代码 SHA256 区分。本文保留本阶段当时的 v2 标识、精确哈希和实测结果，不作为当前升版要求；金标的历史选择已改用代码哈希。详见 [编号修正记录](2026-12-04-conversion-version.md)。

## 目标与范围

上轮全量基线有 268,881 行 unknown，其中 `charslot` 未知指令项为 203,633 行。本任务从原始语料独立核对高频指令的参数和上下文，建立真实预期后，减少演出噪声并明确正文承载形式。优先研究 `charslot` 及 `subtitle`，不按出现数量一概折叠，不执行剧情分支，不解析资源为人物或事实。

沿用 Python 标准库与原文库；只读固定源和正式校正账本。保留前序未提交修改、历史导出和节点页。新增产物使用独立忽略目录，不覆盖上轮基线；不扩展前端、不调用模型、不提交或推送。

## 验收条件

- [x] 独立记录真实语法、属性组合、正文与异常实例；预期先于规则修改冻结，辅助分析报告不作为引擎语法依据。
- [x] 仅支持证据足够的参数及形式，保留完整属性和原文；陌生参数、畸形、正文尾随与不支持转义保持可见并告警。
- [x] 正文承载指令保留完整文字与上下文；资源/槽位不被解释为人物身份，分支不执行。
- [x] 新转换版本与代码哈希明确，旧基线可回查；规则变化后旧人工修订不静默套用，源与稳定原文地址保持不变。
- [x] 小样本及既有难例通过后，执行全量证据审计、前后迁移清单、重复生成验证；未目标化的行不发生无解释变化，原文与正式修订保全。
- [x] 更新命令说明、实际结果和剩余限制，复查最终差异与链接后归档。

## 实施步骤

- [x] 检查工作区、基线与设计，保存任务计划。
- [x] 独立语法体检并冻结真实预期。
- [x] 实现小步规则与版本更新，执行单元、真实金标及校正适用性测试。
- [x] 全量导出、证据审计、迁移对照、重复及保全检查。
- [x] 更新进度和交接、复查并归档。

## 问题与决定

仅减少 unknown 数不能说明阅读或抽取质量提升。`charslot` 槽位/资源仍是演出信息；承载正文的字幕不应作为无文本演出折叠。具体边界已按独立原文冻结：

- `charslot` 仅支持大小写不敏感的四键 `slot/name/focus/duration`，严格完整标签转为 cue，短提示含全部四键原值；裸标签也是 cue，不推断清空、退场、人物身份或说话者。动作、位置、效果与疑似拼写错误等其余参数继续 unknown。本轮不为增加覆盖率扩展到原文出现的全部 47 个键。
- `Subtitle` 非空且带引号的 `text` 逐字作为 text，富文本、空格、标点不解析；空 text 或无 text 作 cue，不解释为关闭/清除。只接受已见的 `text/x/y/alignment/size/delay/width/multi/duration/hidelog/block/fadetime/afrom/ato`；即使 `hidelog=true` 或 `duration=0` 也不能删除正文。
- 不解码属性转义，不选重复键赢家，不丢弃尾随正文。槽位/字幕均不执行分支；已有 Decision/Predicate 顺序与原值保留。转换版本改为 `compact-playback-v2`，原文地址、schema 和校正协议不改。
- name 里的空格照录，不校验或修复资源名。真实相同资源后出现“戍卫队成员A/B”的不同署名，是不能按立绘合并人物的直接反例。

## 验证记录

基线代码 `compact-sample-v1`，全量统计与审计见前序计划。新产物独立保存在 `data/derived/playback-rules-2026-12-04/`；修改前已保存四个旧处理模块、原文 SHA 和正式账本记录、770 个旧目标描述，旧全量目录不写入。

1. 独立调查直接读取固定 SHA `7e560050b03c34661db1d322d008733072352b2a` 的 SQLite 原字节及物理行，不调用 compact。Charslot 冻结候选 `.scratch/playback-charslot-gold.json` SHA256 `75c16e9146a2ffba2395c0f34a21bb18d2560d720961adc377c6142e0a7d3d91`，12 组、38 条 segment 断言；Subtitle 候选 `.scratch/playback-subtitle-gold.json` SHA256 `808ea9656cbca409fb1c0c4cf8f8c74db6f7ecc180f667100f08ffdc195ec1bd`，10 组、33 条字幕目标。候选生成后才修改各自规则，提交用金标仅精简重复上下文/统计。
2. 剧情/相关文本 Charslot 前缀 203,672 行，其中严格完整 203,633、四键 188,657（含裸标签 30,360）；重复 24、分隔异常 7、非空尾随 8；辅助报告另 14 行不用于制定规则。四键 name 出现 150,959 次，空 1、含空白 232（尾随 230、内部 2），无反斜杠/非 ASCII/标签括号，不能因此验证资源有效性。Subtitle 8,293 行/625 文件：含 text 6,083、裸 2,200、仅演出参数 10；富文本 256、反斜杠 27、重复 x/y 2、空 text 1、尾随正文 0。
3. 已通过 Subtitle 小步验证：`PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=error::ResourceWarning PYTHONPATH=pipeline python3 -m unittest discover -s tests -p test_compact.py -v`，29 项/0.048 秒；当时尚未加入 Charslot 测试。独立真实 Subtitle 两项/0.389 秒通过，33 个字幕目标与控制上下文未放宽预期。
4. 合并时发现 Charslot 候选一处 expected 写成小写 `duration`，但其原文与说明均是 `Duration`；已按冻结原文修正提交 fixture 的键表示，cue/字面保留预期不变，不依据转换输出来调整。最终 `tests/fixtures/playback_gold.json` 为 22 组、73 条逐段断言、213 行上下文、22 路径，SHA256 `f4b21e05896a651da0e18a43e9f261f2577be522fb2c5576446de082dece87ef`；独立物理行/字节检查与真实转换三项通过（0.823 秒）。
5. 完整 Charslot/Subtitle 单元 32 项通过（0.056 秒）。首次全回归 244 项用时 28.159 秒，旧金标三条历史 unknown 断言失败：`story-04:642` 槽位成为 cue，`story-06:296/298` 字幕成为 text。重新直接阅读固定原文后，在原 fixture 中显式保存 v1/v2 两套精确预期，而非删除旧预期或放宽匹配；未来版本不能静默回退。`*gold.py` 五项再通过（3.759 秒），加载保存的旧 compact 模块回放历史金标两项也通过，记录在 `baseline-gold-replay.log`。
6. 正式完整回归命令：`PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=error::ResourceWarning PYTHONPATH=pipeline python3 -m unittest discover -s tests -v`。**244 项、26.422 秒、全部通过，无跳过或资源警告**，输出为 `regression.log`。22 个金标路径的完整文件导出/审计先通过：985,143 字节、17,200 片段、1,239 unknown，导出 1.617 秒、审计 1.343 秒，记录为 `sample-acceptance.json`。
7. 全量 export 106.957 秒、audit 91.527 秒：5,893 文件、68,748,339 字节、1,164,412 片段、10,933 控制前缀，证据审计通过，记录为 `full-acceptance.json`。语法分类复用当前单行规则；字节/地址/覆盖独立复核，独立真实预期另外由金标检查，不冒称全库语义正确率。
8. 与旧底稿逐行对照，1,398 文件的 196,921 行变化仅为 `charslot unknown→cue` 188,657、`subtitle unknown→text` 6,053、`subtitle unknown→cue` 2,211；其余 967,491 行整个片段相等。全部原文、来源和行/字节位置不变，未目标化的变化为零；明细与汇总为 `changes.jsonl`、`migration.json`。对白 381,055、折叠 221,339、choice 4,401、condition 5,901 的数量均未改变。
9. unknown 由 268,881（23.0916%）降为 71,960（6.1799%），减少 73.2372%；其中辅助报告 111 行、其他来源 71,849 行。原始前缀、来源角色和控制计数不变；剩余问题保留全文/警告。`quality-summary.json` 保存分布；初次辅助汇总脚本误读不存在的 `stats.segments` 导致 `KeyError: 'segments'`，按实现改用 `stats.source_lines` 后通过，未影响导出或转换代码。
10. 第二次全量导出 106.783 秒，含清单共 5,899 文件与首次逐字节一致。原文库 SHA256 仍为 `badc63e44a4d29122a8da351195c2594c8cb37176107b148321d3627df309925`，旧清单未变，正式账本前后均为零条且保留全部旧记录；记录为 `reproducibility.json`。这些用时是本机实测，不作为性能承诺；没有模型/API 成本和新增生产依赖。
11. 9 范围的 770 个旧/新目标 ID 一致。隔离 `rule-migration.sqlite3` 验证旧文本修订和注记即使自动文本不变，也因规则基准变化进入 needs_review 且无展示覆盖；新基准显式确认后可应用，随后撤回成功。正式账本不写入，记录为 `correction-migration.json`；该检查未实现完整 scope 退役的历史依赖失效登记。
12. `code-bindings.json` 验证四个处理模块中仅 `compact.py` 改变，新 SHA256 为 `3a160a2a2f52db7ff9806ca1ee7a251cdfea025485c736f681438033051dab05`；旧版与其他三个模块均保存于 `baseline-code/`。原文地址、JSON/SQLite schema 与校正协议未变化，因此无需新增架构决策。最终文档链接、Python/JSON 语法、差异与忽略范围核对通过。

复现新目录的导出/审计用 [剧情转换说明](../../corpus-reading.md) 的命令；一次性分阶段验收脚本保留在 `.scratch/playback_acceptance.py`，其原输出根目录不可复用。上述相对报告路径均位于 `data/derived/playback-rules-2026-12-04/`；原始数据和临时产物不提交。

## 交接

独立语法调查、最小规则、小样本、全量证据审计、前后对照和重复验证均完成。新版底稿为 `data/derived/playback-rules-2026-12-04/full/`，旧版与旧处理模块保留；既有正式节点服务维持旧缓存，本轮不重启或扩展。重启采用新规则后，旧人工修订须重新确认基准。

剩余 71,960 unknown 仍含动作/位置/音轨参数、`multiline`/`popupdialog` 尾随正文、`sticker` 和转义等形式。下阶段先按实际原文补承载正文与上下文的难例，再推进独立人物 ID/上下文别名样本；不能把 unknown 降低视为事实抽取就绪。没有已知阻塞，本轮未提交、推送或发布。
