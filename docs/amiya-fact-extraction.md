# 阿米娅事实抽取对照

模型读取一段剧情、一份履历和两份临床档案，返回 30 条。预先列出的 12 条参考内容全部覆盖。两份临床档案的四个数值各自引用到对应字段内的具体片段。[人工参考](../tests/fixtures/amiya_fact_reference.json) · [模型输出](../tests/fixtures/amiya_fact_model_run.json)

| 原文位置 | 人工参考 | 模型结果 |
|---|---|---|
| 剧情第 30 行 | 阿米娅对整合运动的行动表示惊讶 | C01。能从对白看出惊讶和困惑，复用时宜写成「表示惊讶」，贴近可观察到的对白。 |
| 剧情第 38 行 | 杜宾判断攻势猛烈且有预谋 | C05、C06。保留杜宾的判断。 |
| 剧情第 39 行 | 杜宾称小队已救出博士，救出地点机密且受到渗透 | C07–C09。三点均保留为杜宾所说。 |
| 剧情第 40 行 | 杜宾推测切尔诺伯格多处可能遇袭 | C10。保留「可能」。 |
| 履历第一句 | 阿米娅是罗德岛公开领袖，拥有内部最高执行权 | C11、C12。两点均定位到第一句。 |
| 履历第二句 | 履历评价阿米娅深受信任且能胜任领导工作 | C14、C15。保留为履历评价。 |
| 履历第三句 | 她领导罗德岛，为感染者及摆脱矿石病影响而努力 | C16–C18。保留履历所述的时间。 |
| 两份临床档案第一段 | 两份记录均在各自所述阶段确认感染 | C19、C25。分别引用各自的诊断。 |
| 第一份临床档案第 2、5 片段 | 融合率 19%，血液源石结晶密度 0.27u/L | C23、C24。各自引用对应片段。 |
| 第二份临床档案第 2、5 片段 | 融合率 20%，血液源石结晶密度 0.29u/L | C29、C30。各自引用对应片段。 |

[剧情原文](https://github.com/Kengxxiao/ArknightsGameData/blob/7e560050b03c34661db1d322d008733072352b2a/zh_CN/gamedata/story/obt/main/level_main_00-01_beg.txt#L30-L40) · [履历](https://github.com/Kengxxiao/ArknightsGameData/blob/7e560050b03c34661db1d322d008733072352b2a/zh_CN/gamedata/excel/handbook_info_table.json#L11319) · [第一份临床档案](https://github.com/Kengxxiao/ArknightsGameData/blob/7e560050b03c34661db1d322d008733072352b2a/zh_CN/gamedata/excel/handbook_info_table.json#L11337) · [第二份临床档案](https://github.com/Kengxxiao/ArknightsGameData/blob/7e560050b03c34661db1d322d008733072352b2a/zh_CN/gamedata/excel/handbook_info_table.json#L11424)

30 条的引用均有效。复核时，28 条可直接保留，C01 可收紧为对对白表现的描述，C02 可保留杜宾原来的反问语气。其余新增内容包括现场干员的说法、履历中的外表描述和两份档案中的检查所见。遮盖处保持未知，两份数值仍按各自档案陈列，先后和病情趋势均留待有时间证据时判断。
