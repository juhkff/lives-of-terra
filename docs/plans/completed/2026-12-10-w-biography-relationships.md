# 维什戴尔列传人物关系补写

- 状态：已完成
- 更新日期：2026-12-10
- 关联：[阅读性修订](2026-12-10-w-biography-reading-edit.md)

## 目标与验收

在关键人物出场时交代其身份和与 W 的关系，在阵营变化时补足理解人物选择所需的前情。保留切尔诺伯格开场和授名主线。核对补充事实的原文位置，并在单独版本中重放与逐句核查。

## 改写与验证

交代阿米娅、博士与塔露拉在切尔诺伯格的各自身份。以归队和共同反击写出赫德雷、伊内丝与 W 的关系。点明特蕾西娅与特雷西斯各自所率的阵营，以及博士和凯尔希在巴别塔的旧经历。补出米莎与碎骨的亲缘，接回制动口令的来历。归乡段说明曼弗雷德、帕尤卡卡和弗莱蒙特各自在场的缘由。

新版保留 14 段，共 65 个逐句证据条目。在独立版本的编辑决定副本追加 8 条背景复核。两轮重放清单字节一致，65 处出处编号连续、状态有效，原有 6 条引语全部逐字命中。此前阅读稿及两个原账本通过 SHA256 对照。

```bash
edition=data/derived/w-full-2026-12-09.75t9gt_5/relationships-2026-12-10
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=pipeline
python3 "$edition/build_draft.py"
python3 "$edition/replay/w_checkpoint.py" "$edition" data/records/raw.sqlite3
python3 "$edition/replay/w_quote_check.py" "$edition" data/records/raw.sqlite3
```

该目录下的 `biography-reading-current.md` 为补写后的阅读稿。
