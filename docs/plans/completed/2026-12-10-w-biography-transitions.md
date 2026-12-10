# 维什戴尔列传转场修订

- 状态：已完成
- 日期：2026-12-10
- 关联规范：[列传写法](../../biography-writing.md)、[列传写作与审稿 Skill](../../../.agents/skills/terra-biography-writing/SKILL.md)

## 目标与验收

用项目改编的写作 Skill 审阅上一版。核心城的立场变化、伦蒂尼姆的合作和撤军、飞空艇到告别的转场应能仅凭正文读懂。新增叙述必须有固定原文地址，保留人物说法及异文。

## 实施

- [x] 通读上一版并核对关键原文。
- [x] 独立保存正文与追加的编辑决定。
- [x] 重放与逐字校验引语，更新项目进度。

## 修订与验证

塔露拉当面点破埋伏，凯尔希与 W 因共同目标暂时合作。伦蒂尼姆段交代罗德岛与 W 的合作关系，再写飞空艇进入源石、三人对特蕾西娅行动的分歧，以及萨卡兹为何急于撤军。

新版有 16 段、88 个逐句证据条目。两次重放报告及所列输出哈希一致，6 条原稿引语通过逐字校验，正文出处链接与编号一一对应。新版日志在上一版基础上追加 5 条决定。原文库、正式校正账本、原编辑日志与上一版正文及日志的哈希核对通过。

从仓库根目录复现：

```bash
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=pipeline
edition=data/derived/w-full-2026-12-09.75t9gt_5/transitions-2026-12-10
python3 "$edition/build_draft.py"
python3 "$edition/replay/w_checkpoint.py" "$edition" data/records/raw.sqlite3
python3 "$edition/replay/w_quote_check.py" "$edition" data/records/raw.sqlite3
sha256sum -c "$edition/input-hashes.sha256"
```

## 交接

续改以 `data/derived/w-full-2026-12-09.75t9gt_5/transitions-2026-12-10/biography-reading-current.md` 为阅读底稿。同目录保存正文输入、追加式编辑日志、逐句证据和两次重放报告。

重放依赖该全量运行目录中的原始批次和核对记录、同级 `continuity-2026-12-10/` 版的构建脚本和编辑日志，以及固定原文库。上述运行材料由本机保存，Git 提交保存写作规范、Skill 和验收记录。跨工作区接续时须另行恢复运行材料。
