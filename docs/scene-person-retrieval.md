# 逐段认人与搜名字对照

在四组真实剧情中选定八处人物位置，人工核对后交给独立模型。六处可归属的位置里，直接在目标行搜已知姓名能找到三处，逐段认人找到了六处。另外两处留待确认。这八处的判读中观察到零次误认。样本专门选了容易混淆的位置，结果只代表这批材料。

| 人物与位置 | 逐段判断的依据 | 目标行搜名字 |
|---|---|---|
| 费斯特，第 64、68 行 | 两句署名都是「？？？」。先核对同一轮对话和双方称呼，再联系第 185 行的相同称呼及第 191、193 行的自报姓名与具名署名。 | 两处均漏掉 |
| 费斯特，第 193 行 | 自报姓名后以费斯特署名继续发言。 | 找到 |
| 维什戴尔，第 385 行 | 海蒂回顾前一晚的行动，点出 W 后用「她」接着讲。记录为被提到。 | 找到 |
| 被 W 挡住的雇佣兵首领，第 385 行 | 台词交代了此人与 W 的不同角色。该片段内身份待确认。 | 待确认 |
| 杰拉尔德，第 421、422 行 | 第 421 行开头的「他」承接上一行的杰拉尔德。第 422 行把猎户与雇佣兵写成他的两种状态。 | 找到第 422 行 |
| 被俘的雇佣兵，第 234 行 | 片段只交代这人被俘及其提供的消息。身份待确认。 | 待确认 |

如果把搜索范围扩大到整组片段，单用姓名也能找到涉及费斯特、维什戴尔和杰拉尔德的三组候选。逐段判断在这个样本里增加的是**具体哪行属于谁、这个人是在发言还是被提到**。三个可归属的片段组都有姓名锚点。后续扩大样本时，可加入整段都只写代称、需要跨段证据的案例，单独比较召回和误认。

[人工参考和原文路径](../tests/fixtures/scene_person_reference.json) · [模型输出的归属和证据行](../tests/fixtures/scene_person_model_run.json)

固定版本原文见[费斯特的匿名发言](https://github.com/Kengxxiao/ArknightsGameData/blob/7e560050b03c34661db1d322d008733072352b2a/zh_CN/gamedata/story/obt/main/level_main_10-04_beg.txt#L61-L72)、[费斯特自报姓名](https://github.com/Kengxxiao/ArknightsGameData/blob/7e560050b03c34661db1d322d008733072352b2a/zh_CN/gamedata/story/obt/main/level_main_10-04_beg.txt#L183-L193)、[海蒂回顾行动](https://github.com/Kengxxiao/ArknightsGameData/blob/7e560050b03c34661db1d322d008733072352b2a/zh_CN/gamedata/story/obt/main/level_main_10-12_beg.txt#L382-L394)、[杰拉尔德的叙述](https://github.com/Kengxxiao/ArknightsGameData/blob/7e560050b03c34661db1d322d008733072352b2a/zh_CN/gamedata/story/activities/act26side/level_act26side_06_beg.txt#L420-L422)和[被俘雇佣兵](https://github.com/Kengxxiao/ArknightsGameData/blob/7e560050b03c34661db1d322d008733072352b2a/zh_CN/gamedata/story/activities/act17d0/level_act17d0_07_beg.txt#L232-L234)。
