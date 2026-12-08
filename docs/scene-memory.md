# 逐段认人的持久化与增量处理

逐段认人的 SQLite 库保存任务清单、模型判断和原文位置。每个任务认领连续的原始行，默认最多 96 行，并附上前后各最多 16 行供模型理解。模型还可读取指定的其他任务。每条判断保留原始文件版本和行号。每条有署名的目标对白必须有一条发言记录，认不出时人物 ID 填 `null`。通过校验并入库后该任务记为完成，待确认的发言仍可回查。

## 使用方式

以下命令从仓库根目录执行，`SNAPSHOT` 是原文库的快照 ID，`PLAN` 和 `JOB` 分别来自计划与覆盖清单。`--processor` 应包含实际模型、提示词和人物目录版本。模型执行器从标准输入读取一份请求 JSON，从标准输出返回一份结果 JSON，由部署方提供。也可以先导出请求，独立判读后导入结果。

```bash
export PYTHONPATH=pipeline
python3 -m lot.scene_memory --memory-db data/records/scene-memory.sqlite3 plan "$SNAPSHOT" --processor MODEL-PROMPT-CATALOG
python3 -m lot.scene_memory --memory-db data/records/scene-memory.sqlite3 coverage "$PLAN"
python3 -m lot.scene_memory --memory-db data/records/scene-memory.sqlite3 request "$PLAN" "$JOB" > request.json
python3 -m lot.scene_memory --memory-db data/records/scene-memory.sqlite3 record request.json result.json
python3 -m lot.scene_memory --memory-db data/records/scene-memory.sqlite3 run "$PLAN" --limit 10 /path/to/model-runner
python3 -m lot.scene_memory --memory-db data/records/scene-memory.sqlite3 history "$PLAN" "$JOB"
python3 -m lot.scene_memory --memory-db data/records/scene-memory.sqlite3 lookup "$PLAN" --person-id "$PERSON_ID"
python3 -m lot.scene_memory --memory-db data/records/scene-memory.sqlite3 delta "$OLD_PLAN" "$NEW_PLAN"
```

`plan --path` 可重复指定路径来做小样本。`run` 默认选取待处理任务，每个结果单独入库，重新执行即可续跑。`request` 和显式 `run --job` 可重复传入 `--context-job` 追加候选。查询省略 `--person-id` 时返回待确认记录。结果包含 `run` 字符串和 `mentions` 数组。数组元素包含目标 `line`、`role`（`speaker`、`mentioned`、`narrated`）、`person_id` 和 `evidence`。证据由 `job_id` 与 `line` 指定，至少包含出现位置。模型执行器应从自己的受控人物目录取 ID。

## 增量范围

- 新快照按文件路径和内容哈希比较。新增或改写文件的任务进入待处理。第一版以整个改写文件为处理单位。原文与已读上下文均一致的全量计划判断可复用。模型、提示词或人物目录版本变化时使用新的 `--processor`。
- 已记录的跨文件上下文如被改写或移除，对应旧任务进入待处理。已有输入位置可作为重跑候选，并由模型检查改写后的原文。过去的判断和引用仍可查询。
- 新增或改写内容还可能揭晓旧人物。`delta` 列出当前已有待确认判断的任务供回查。第一版由调用方挑选新线索并重新提交给模型。自动从全库找出这些线索的召回率仍待测。

覆盖清单可核对每个目标行是否进入任务，以及任务是否已有有效结果。人物是否漏提、认错或证据不足仍要用人工参考检验。本机发言复核可沿用人物校正账本中同一原始位置的生效人工归属。[本机校正台](editor-workflows.md)

## 导入分组判读结果

`lot.scene_batch` 支持将分组判读的 JSON 回复导入原有场景记忆库。`--requests` 指向请求目录，其中包含形如 `J01.request.json` 的原始请求。`--catalog` 指向人物名称到 ID 的 JSON 对象。回复按任务编号分组，每项包含 `speaker_labels` 和 `mentions`。直接署名可按名称写入 `speaker_labels`，需要结合上下文的归属逐条填写 `mentions`。每条为 `[目标行, 角色, 人物名称或 null, [[输入编号, 证据行], ...]]`，输入编号从零起。未输出的有署名发言记录为待确认。使用相同的请求、回复和运行标识可继续导入。

```bash
PYTHONPATH=pipeline python3 -m lot.scene_batch --memory-db "$DB" --requests "$BATCH" \
  --catalog "$BATCH/catalog.json" --run "$RUN_ID" "$BATCH/a.json" "$BATCH/b.json"
```

首批实测规模、对照结果与扩大运行条件见 [首批批量验收](plans/completed/2026-12-08-scene-batch.md)。

需要查找同篇内的额外上下文时，可用 `PYTHONPATH=pipeline python3 -m lot.scene_context --memory-db "$DB" "$PLAN" "$JOB" --line "$LINE"` 查看候选。将候选的 `job_id` 传给 `request --context-job` 即可把原文附到模型请求。排序分数只用于挑选片段，身份判断仍需核对原文。实测见 [跨段检索复测](plans/completed/2026-12-08-scene-context.md)。

## 复核待确认的发言

一次判读后，证据不足的发言以 `person_id: null` 保存，保留原文位置并交人工处理。默认批次把这类结果视为已读。人工可用 `scene_memory lookup "$PLAN"`（省略 `--person-id`）查看待确认项，按返回的文件版本和行号回查，并在有依据时记录判断。证据文件采用普通结果中的 `evidence` 数组格式，须包含目标发言，所有引用须在对应结果的已读范围内。

```bash
PYTHONPATH=pipeline python3 -m lot.scene_review --memory-db "$DB" "$PLAN" \
  propose "$RESULT" "$LINE" "$PERSON_ID" evidence.json --reason "$RATIONALE"
PYTHONPATH=pipeline python3 -m lot.scene_review --memory-db "$DB" "$PLAN" list
PYTHONPATH=pipeline python3 -m lot.scene_review --memory-db "$DB" "$PLAN" \
  decide "$PROPOSAL" reject --author "$AUTHOR" --reason "$REASON"
```

人工可选择 `accept` 或 `reject`。每个结果中的同一条发言最多接受一个身份。早先的候选与决定可以用 `list --history` 查回。校正台的「发言复核」将场景复核与已有署名样本合到同一列表，可以直接核对原文并写入人工决定。`scene_memory lookup` 展示原始模型判断。[本机校正台](editor-workflows.md)

## 查找另一篇剧情里的线索

人工复核时可按需运行 `PYTHONPATH=pipeline python3 -m lot.scene_cross_file --memory-db "$DB" "$PLAN" "$JOB" --line "$LINE" --limit 30`，在同一计划的其他文件中查找正文词语重合的片段。候选的 `job_id` 可传给 `request --context-job`。已知改名案例的证据排第 29，默认返回 5 段时会漏掉。实测约 41 秒一次。详见[复核与跨文件验收](plans/completed/2026-12-08-scene-review.md)。
