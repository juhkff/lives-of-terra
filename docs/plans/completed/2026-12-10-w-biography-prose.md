# 维什戴尔列传句式修订

- 状态：已完成
- 更新日期：2026-12-10
- 关联：[人物关系补写](2026-12-10-w-biography-relationships.md)

## 范围与验收

按段调整重复的主谓句。用起伏不同的句子安排事件、行动与结果，人物换手时交代清楚是谁。复读正文并通过两轮独立重放，核对逐句出处和原有引语。

## 验证与交接

复读时重点核对赫德雷之后转回 W 的指代、核心城跌落的不同说法，以及归途上谁要求斥候改口。新版为 14 段，按新句界生成 73 个出处条目，每段沿用上一版相同的一组断言。两轮重放清单字节一致，6 条引语全部逐字命中，出处连续并可回查。上一版和账本通过哈希复验。

```bash
edition=data/derived/w-full-2026-12-09.75t9gt_5/prose-2026-12-10
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=pipeline
python3 "$edition/build_draft.py"
python3 "$edition/replay/w_checkpoint.py" "$edition" data/records/raw.sqlite3
python3 "$edition/replay/w_quote_check.py" "$edition" data/records/raw.sqlite3
```

新版阅读稿位于该目录下的 `biography-reading-current.md`。
