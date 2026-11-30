"""Verify the pinned source checkout without fetching or executing source data.

Run with ``PYTHONPATH=pipeline python3 -m lot.source --source PATH``.
Add ``--output PATH`` to create a new metadata record after validation.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from typing import Any


@dataclass(frozen=True)
class DirectoryExpectation:
    path: str
    files: int
    txt_files: int | None = None


@dataclass(frozen=True)
class TableExpectation:
    path: str
    keys: tuple[str, ...]
    count: int
    name: str


@dataclass(frozen=True)
class SourceManifest:
    repo: str
    commit: str
    data_version: str
    directories: tuple[DirectoryExpectation, ...]
    tables: tuple[TableExpectation, ...]
    version_path: str = "zh_CN/gamedata/excel/data_version.txt"


BASELINE = SourceManifest(
    repo="https://github.com/Kengxxiao/ArknightsGameData",
    commit="7e560050b03c34661db1d322d008733072352b2a",
    data_version="Stream://torappu-data/v079/rel79.0",
    directories=(
        DirectoryExpectation("zh_CN/gamedata/excel", 59),
        DirectoryExpectation("zh_CN/gamedata/story", 5894, 5893),
        DirectoryExpectation("zh_CN/gamedata/art", 5),
    ),
    tables=(
        TableExpectation("zh_CN/gamedata/excel/story_review_table.json", (), 491,
                         "story_review_table"),
        TableExpectation("zh_CN/gamedata/excel/handbook_info_table.json",
                         ("handbookDict",), 448, "handbook_info_table.handbookDict"),
        TableExpectation("zh_CN/gamedata/excel/charword_table.json",
                         ("charWords",), 18636, "charword_table.charWords"),
        TableExpectation("zh_CN/gamedata/excel/character_table.json", (), 1437,
                         "character_table"),
    ),
)


class SourceValidationError(ValueError):
    """The checkout or metadata destination did not pass validation."""


def _git(source: Path, *args: str) -> bytes:
    # Status must not run a repository-supplied fsmonitor or refresh its index.
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    env["GIT_NO_LAZY_FETCH"] = "1"
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "--no-replace-objects",
             "-c", "core.fsmonitor=false",
             "-C", str(source), *args],
            capture_output=True, env=env, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceValidationError(f"无法运行 Git: {exc}") from exc
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise SourceValidationError(f"Git {' '.join(args)} 失败: {detail}")
    return result.stdout


def _text(source: Path, *args: str) -> str:
    return _git(source, *args).decode("utf-8").strip()


def _normal_repo(url: str) -> str:
    return url.removesuffix("/").removesuffix(".git")


def _under(path: str, directory: str) -> bool:
    return path.startswith(directory + "/")


def _worktree_files(source: Path) -> list[Path]:
    files = []

    def fail(exc: OSError) -> None:
        raise exc

    for root, directories, names in os.walk(source, followlinks=False, onerror=fail):
        root_path = Path(root)
        if root_path == source:
            directories[:] = [name for name in directories if name != ".git"]
            names = [name for name in names if name != ".git"]
        for name in directories:
            path = root_path / name
            if path.is_symlink():
                raise SourceValidationError(f"源目录不允许符号链接: {path.relative_to(source)}")
        for name in names:
            path = root_path / name
            if not stat.S_ISREG(path.lstat().st_mode):
                raise SourceValidationError(f"源文件必须为普通文件: {path.relative_to(source)}")
            files.append(path)
    return sorted(files, key=lambda path: path.relative_to(source).as_posix())


def _inventory(source: Path, manifest: SourceManifest) -> list[dict[str, Any]]:
    tree = {}
    for entry in _git(source, "ls-tree", "-r", "-z", "HEAD").split(b"\0"):
        if not entry:
            continue
        info, raw_path = entry.split(b"\t", 1)
        mode, kind, oid = info.decode("ascii").split()
        tree[raw_path.decode("utf-8")] = (mode, kind, oid)

    object_format = _text(source, "rev-parse", "--show-object-format")
    if object_format not in ("sha1", "sha256"):
        raise SourceValidationError(f"不支持的 Git 对象格式: {object_format}")
    inventory = []
    for path in _worktree_files(source):
        relative = path.relative_to(source).as_posix()
        if relative not in tree:
            raise SourceValidationError(f"实际 checkout 含未跟踪或忽略文件: {relative}")
        mode, kind, oid = tree[relative]
        if kind != "blob" or mode not in ("100644", "100755"):
            raise SourceValidationError(f"不支持的源文件类型: {relative} ({mode} {kind})")
        size = path.stat().st_size
        sha256 = hashlib.sha256()
        blob = hashlib.new(object_format)
        blob.update(f"blob {size}\0".encode("ascii"))
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                sha256.update(chunk)
                blob.update(chunk)
        if blob.hexdigest() != oid:
            raise SourceValidationError(f"源文件内容与 HEAD 不符: {relative}")
        inventory.append({"path": relative, "size": size, "sha256": sha256.hexdigest()})

    actual = {entry["path"] for entry in inventory}
    # ls-tree also contains paths omitted by sparse checkout. Require only the
    # selected directories in full; report other files actually materialized.
    missing = [path for path in tree if path not in actual and any(
        _under(path, directory.path) for directory in manifest.directories
    )]
    if missing:
        raise SourceValidationError("目标目录缺少已提交文件: " + ", ".join(sorted(missing)[:5]))
    return inventory


def validate_source(
    source: str | Path, *, manifest: SourceManifest = BASELINE,
) -> dict[str, Any]:
    """Return verified metadata; perform no fetches or writes.

    The manifest argument allows small local fixtures. The CLI always uses the
    historical BASELINE, without options for overriding its repository or SHA.
    Stop other writers while validating and retain the checkout unchanged.
    """
    source = Path(source).resolve()
    if not source.is_dir():
        raise SourceValidationError(f"源目录不存在: {source}")
    try:
        root = Path(_text(source, "rev-parse", "--show-toplevel")).resolve()
        if root != source:
            raise SourceValidationError(f"--source 必须是 Git checkout 根目录: {root}")
        commit = _text(source, "rev-parse", "--verify", "HEAD")
        if commit != manifest.commit:
            raise SourceValidationError(f"提交不符: 预期 {manifest.commit}，实际 {commit}")
        origin = _text(source, "remote", "get-url", "origin")
        if _normal_repo(origin) != _normal_repo(manifest.repo):
            raise SourceValidationError(f"origin 不符: 预期 {manifest.repo}，实际 {origin}")
        status = _git(source, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        if status:
            detail = status.decode("utf-8", errors="replace").replace("\0", "\n").strip()
            raise SourceValidationError(f"源 checkout 存在修改或未跟踪文件:\n{detail}")

        inventory = _inventory(source, manifest)
        per_dir = {}
        for directory in manifest.directories:
            entries = [entry for entry in inventory if _under(entry["path"], directory.path)]
            counts = {"files": len(entries), "txt_files": sum(
                entry["path"].endswith(".txt") for entry in entries
            )}
            per_dir[directory.path] = counts
            if counts["files"] != directory.files:
                raise SourceValidationError(
                    f"{directory.path} 文件数不符: 预期 {directory.files}，实际 {counts['files']}"
                )
            if directory.txt_files is not None and counts["txt_files"] != directory.txt_files:
                raise SourceValidationError(
                    f"{directory.path} txt 数不符: 预期 {directory.txt_files}，"
                    f"实际 {counts['txt_files']}"
                )

        version_content = (source / manifest.version_path).read_bytes().decode("utf-8")
        version_lines = version_content.splitlines()
        data_version = version_lines[0].strip() if version_lines else ""
        if data_version != manifest.data_version:
            raise SourceValidationError(
                f"数据版本不符: 预期 {manifest.data_version}，实际 {data_version}"
            )
        table_counts = {}
        for table in manifest.tables:
            with (source / table.path).open(encoding="utf-8") as stream:
                value = json.load(stream)
            for key in table.keys:
                if not isinstance(value, dict) or key not in value:
                    raise SourceValidationError(f"{table.path} 缺少对象字段 {key}")
                value = value[key]
            if not isinstance(value, dict):
                raise SourceValidationError(f"{table.name} 必须是 JSON 对象")
            table_counts[table.name] = len(value)
            if len(value) != table.count:
                raise SourceValidationError(
                    f"{table.name} 条目数不符: 预期 {table.count}，实际 {len(value)}"
                )

        # Catch ordinary concurrent checkout/index changes before returning.
        if _text(source, "rev-parse", "HEAD") != commit or _git(
            source, "status", "--porcelain=v1", "-z", "--untracked-files=all"
        ):
            raise SourceValidationError("校验过程中源 checkout 发生变化，请停止写入后重试")
        sparse_paths = [directory.path for directory in manifest.directories]
        extra_files = [entry["path"] for entry in inventory if not any(
            _under(entry["path"], directory) for directory in sparse_paths
        )]
        return {
            "schema_version": 1,
            "repo": manifest.repo,
            "commit": commit,
            "commit_date": _text(source, "show", "-s", "--format=%cI", "HEAD"),
            "data_version": data_version,
            "data_version_file": {"path": manifest.version_path, "content": version_content},
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "sparse_paths": sparse_paths,
            "files": len(inventory),
            "selected_files": sum(counts["files"] for counts in per_dir.values()),
            "per_dir": per_dir,
            "extra_files": extra_files,
            "table_counts": table_counts,
            "counting": {
                "files": "All actual regular checkout files recursively, excluding .git; not git ls-files.",
                "selected_files": "Actual files under sparse_paths; each directory includes all descendants.",
                "extra_files": "Actual checkout paths outside sparse_paths, included in files and inventory.",
                "txt_files": "Case-sensitive .txt suffix; included in each directory's files count.",
                "inventory": "Paths relative to checkout root; sizes and SHA256 cover raw file bytes verified against HEAD blobs.",
                "table_counts": "Number of keys in each named JSON object (after selecting the named nested field).",
                "fetched_at": "UTC time this local checkout passed verification; not upstream fetch completion time.",
            },
            "inventory": inventory,
        }
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SourceValidationError(f"读取源文件失败: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验固定历史版本源；不下载、不修改源文件。")
    parser.add_argument("--source", required=True, type=Path, help="源 Git checkout 根目录")
    parser.add_argument("--output", type=Path, help="新 metadata 文件；省略时仅校验，拒绝覆盖已有文件")
    args = parser.parse_args(argv)
    try:
        if args.output is not None:
            if args.output.exists() or args.output.is_symlink():
                raise SourceValidationError(f"拒绝覆盖已有 metadata: {args.output}")
            if args.output.resolve().is_relative_to(args.source.resolve()):
                raise SourceValidationError("metadata 必须写在源 checkout 之外")
        metadata = validate_source(args.source)
        if args.output is not None:
            # Exclusive creation also protects history if another writer wins
            # between the existence check and this write.
            payload = json.dumps(metadata, ensure_ascii=False, indent=2) + "\n"
            with args.output.open("x", encoding="utf-8") as stream:
                stream.write(payload)
        summary = {key: value for key, value in metadata.items() if key != "inventory"}
        summary["inventory_entries"] = len(metadata["inventory"])
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    except (SourceValidationError, OSError) as exc:
        print(f"源校验失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
