# 换工具与换机恢复

同目录换工具时保留工作树，在仓库根目录按[接手流程](../.agents/workflows/session.md)检查。若迁移机器，先确认目标端有相同 Git 版本和要保留的本地改动，尤其是未跟踪文件。只克隆已提交版本会缺少这些改动。模型权限、密钥、外部服务与会话历史由各工具管理。

## 环境检查

使用 Python 3（本机验证为 3.14.7，需 sqlite3）、Git。Node 用于部分编辑器测试。POSIX shell 命令见下，其他环境将 `PYTHONPATH` 指向仓库内的 `pipeline` 后执行 Python 命令。

```bash
PYTHONPATH=pipeline python3 -B -m lot.workspace check
PYTHONPATH=pipeline python3 -B -m lot.workspace check --require-raw
```

基础检查核对协作文件、Git 是否可用，列出本机路径，有原文库时只读检查库类型及固定来源提交的文件数。无数据也能做文档和部分测试。第二条额外要求该提交至少有一个已导入文件。全量基线为 5,893 份剧情文本和三表。文件数不能代替[完整审计](../README.md#当前可用命令)。检查不联网、不启动服务、不调用模型。

## 保存与恢复

- **可重建的原文**。保留 `data/source/` 的固定 checkout 与取数元数据，或按[恢复记录](plans/completed/2026-11-30-source-recovery.md)重新取得。`data/records/raw.sqlite3` 可随库快照转移，也可按[项目入口](../README.md#当前可用命令)先样本再全量导入剧情和结构化表，分别审计。
- **本机记录**。盘点 `data/records/` 的所有库，特别是 `corrections.sqlite3`、`person-editor.sqlite3` 和 `scene-editor.sqlite3`。保留各自文件名和用途，避免误用演示库。暂停各写入端后用下方脚本生成独立快照。保留其他元数据。多库之间需要同一时间点时，整个备份期间保持停写。
- **成稿、试验与历史**。保留 `data/derived/` 中需要重放的完整工作目录，含输入、原始响应、编辑记录、证据和脚本。维什戴尔要保留整个 `w-full-2026-12-09.75t9gt_5/` 及历版，当前确认稿位于 `ending-2026-12-16/`。检查依赖的 `.scratch/` 脚本及绝对路径。重跑模型未必产生相同结果。私有语料和日志留在受控位置，传输前检查敏感信息。

### 共享材料试验

Git 保留提示词、样本、测试和[各轮验收记录](README.md)。复验历史模型回复时，另行迁移 `data/derived/` 下的对应目录，保持目录名和相对位置。第四轮复用第三轮的候选，两轮需一起保留。

| 轮次 | 依次对应的本机目录 |
|---|---|
| 第一至第四轮 | `shared-2026-12-17/`、`materials-2026-12-18/`、`context-2026-12-18/`、`topics-2026-12-18/` |
| 第五至第八轮 | `links-2026-12-18/`、`speakers-2026-12-18/`、`mentions-2026-12-18/`、`targets-2026-12-18/` |

恢复原文库和第八轮目录后，在根目录运行 `PYTHONPATH=pipeline python3 -B data/derived/targets-2026-12-18/check.py`，可离线复验[两版角色核查](plans/completed/2026-12-18-role-targets.md)的八份输入与回复。缺少本机记录时，常规测试会跳过相应的历史对照。

### 本地 SQLite 快照示例

在根目录执行。把 `dest` 改为私有备份位置下的新目录。示例在本机忽略目录演练，换机前另存独立副本。失败时保留现场，使用新目录重试。

```python
from contextlib import closing
from pathlib import Path
import sqlite3

dest = Path('.scratch/records-snapshot')
sources = sorted(Path('data/records').glob('*.sqlite3'))
if not sources:
    raise SystemExit('未找到本机库')
dest.mkdir(parents=True, mode=0o700)
for path in sources:
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as src:
        with closing(sqlite3.connect(dest / path.name)) as out:
            src.backup(out)
            if out.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise RuntimeError(path.name)
    print(path.name)
```

迁移前为备份文件生成 SHA256 清单，到目标端复核。先在隔离目录按原布局还原，逐库只读执行 `PRAGMA integrity_check`，核对关键表行数、版本、最近的编辑历史及一条成稿证据。确认应用指向新路径，再恢复写入。目标已有记录时先保留双方快照并核对差异，不直接覆盖。只完成本地演练并不代表已有异地备份。
