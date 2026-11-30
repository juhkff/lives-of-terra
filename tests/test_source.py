"""Local Git fixtures for the pinned source validator; never use the network."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lot.source import (
    BASELINE, DirectoryExpectation, SourceManifest, SourceValidationError,
    main, validate_source,
)


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.git("init", "-q")
        self.git("config", "core.hooksPath", "/dev/null")
        self.git("config", "user.name", "Source fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.git("remote", "add", "origin", BASELINE.repo + ".git")
        self.put("zh_CN/gamedata/excel/data_version.txt", "fixture-version\n")
        self.put_json("zh_CN/gamedata/excel/story_review_table.json", {"story": {}})
        self.put_json("zh_CN/gamedata/excel/handbook_info_table.json", {"handbookDict": {"person": {}}})
        self.put_json("zh_CN/gamedata/excel/charword_table.json", {"charWords": {"line": {}}})
        self.put_json("zh_CN/gamedata/excel/character_table.json", {"person": {}})
        self.put("zh_CN/gamedata/story/a.txt", "第一行\n第二行\n")
        self.put("zh_CN/gamedata/story/b.txt", "Other story\n")
        self.put_json("zh_CN/gamedata/story/index.json", {})
        self.put_json("zh_CN/gamedata/art/art.json", {})
        self.put("README.md", "Fixture root file\n")
        self.put("not-selected/hidden.txt", "Tracked but not checked out in sparse mode\n")
        self.commit()
        self.manifest = SourceManifest(
            repo=BASELINE.repo,
            commit=self.git("rev-parse", "HEAD").strip(),
            data_version="fixture-version",
            directories=(
                DirectoryExpectation("zh_CN/gamedata/excel", 5),
                DirectoryExpectation("zh_CN/gamedata/story", 3, 2),
                DirectoryExpectation("zh_CN/gamedata/art", 1),
            ),
            tables=tuple(replace(table, count=1) for table in BASELINE.tables),
        )

    def git(self, *args):
        result = subprocess.run(
            ["git", "-C", str(self.source), *args], check=True,
            capture_output=True, text=True,
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
        )
        return result.stdout

    def put(self, path, text):
        file = self.source / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def put_json(self, path, value):
        self.put(path, json.dumps(value))

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "-qm", "Fixture")

    def update_manifest(self):
        self.commit()
        self.manifest = replace(self.manifest, commit=self.git("rev-parse", "HEAD").strip())

    def validate(self, **kwargs):
        return validate_source(self.source, manifest=kwargs.get("manifest", self.manifest))

    def cli(self, *args, fixture=True):
        stdout, stderr = io.StringIO(), io.StringIO()
        # Only the Python API permits fixture manifests. CLI parsing has no
        # repository/SHA override; patch validation solely for CLI I/O tests.
        original = validate_source
        with redirect_stdout(stdout), redirect_stderr(stderr):
            if fixture:
                with patch("lot.source.validate_source", side_effect=lambda source: original(
                    source, manifest=self.manifest
                )):
                    code = main(["--source", str(self.source), *args])
            else:
                code = main(["--source", str(self.source), *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_inventory_hashes_raw_bytes_and_reports_extra_files(self):
        metadata = self.validate()
        self.assertEqual(metadata["files"], 11)
        self.assertEqual(metadata["selected_files"], 9)
        self.assertEqual(metadata["extra_files"], ["README.md", "not-selected/hidden.txt"])
        self.assertEqual(metadata["per_dir"]["zh_CN/gamedata/story"], {"files": 3, "txt_files": 2})
        self.assertEqual(metadata["table_counts"], {table.name: 1 for table in self.manifest.tables})
        inventory = metadata["inventory"]
        self.assertEqual([entry["path"] for entry in inventory], sorted(entry["path"] for entry in inventory))
        for entry in inventory:
            content = (self.source / entry["path"]).read_bytes()
            self.assertEqual(entry["size"], len(content))
            self.assertEqual(entry["sha256"], hashlib.sha256(content).hexdigest())
            self.assertFalse(entry["path"].startswith(".git/"))
        self.assertEqual(metadata["commit"], self.manifest.commit)
        self.assertTrue(metadata["commit_date"])
        self.assertTrue(metadata["fetched_at"].endswith("+00:00"))

    def test_sparse_checkout_counts_only_actual_files(self):
        self.git("sparse-checkout", "init", "--cone")
        self.git("sparse-checkout", "set", *(entry.path for entry in self.manifest.directories))
        self.assertIn("not-selected/hidden.txt", self.git("ls-files"))
        self.assertFalse((self.source / "not-selected/hidden.txt").exists())
        metadata = self.validate()
        self.assertEqual(metadata["files"], 10)
        self.assertEqual(metadata["extra_files"], ["README.md"])

    def test_missing_source_or_nonroot_fails(self):
        with self.assertRaisesRegex(SourceValidationError, "源目录不存在"):
            validate_source(self.root / "missing", manifest=self.manifest)
        with self.assertRaisesRegex(SourceValidationError, "根目录"):
            validate_source(self.source / "zh_CN", manifest=self.manifest)

    def test_wrong_commit_and_origin_fail(self):
        with self.assertRaisesRegex(SourceValidationError, "提交不符"):
            self.validate(manifest=replace(self.manifest, commit="0" * 40))
        self.git("remote", "set-url", "origin", "https://example.invalid/other")
        with self.assertRaisesRegex(SourceValidationError, "origin 不符"):
            self.validate()

    def test_dirty_staged_and_untracked_changes_fail(self):
        self.put("README.md", "Changed\n")
        with self.assertRaisesRegex(SourceValidationError, "存在修改"):
            self.validate()
        self.git("add", "README.md")
        with self.assertRaisesRegex(SourceValidationError, "存在修改"):
            self.validate()
        self.git("reset", "--hard", "HEAD")
        self.put("untracked.txt", "Untracked\n")
        with self.assertRaisesRegex(SourceValidationError, "未跟踪"):
            self.validate()

    def test_hidden_changes_are_compared_to_head_blobs(self):
        self.git("update-index", "--assume-unchanged", "README.md")
        self.put("README.md", "Hidden change\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        with self.assertRaisesRegex(SourceValidationError, "内容与 HEAD 不符"):
            self.validate()

    def test_replace_refs_cannot_substitute_the_pinned_commit(self):
        original = self.manifest.commit
        self.put("zh_CN/gamedata/story/a.txt", "Replacement content\n")
        self.commit()
        replacement = self.git("rev-parse", "HEAD").strip()
        self.git("replace", original, replacement)
        self.git("reset", "--hard", original)
        self.assertEqual(self.git("status", "--porcelain"), "")
        with self.assertRaises(SourceValidationError):
            self.validate()

    def test_missing_selected_file_with_skip_worktree_fails(self):
        relative = "zh_CN/gamedata/story/a.txt"
        self.git("update-index", "--skip-worktree", relative)
        (self.source / relative).unlink()
        self.assertEqual(self.git("status", "--porcelain"), "")
        with self.assertRaisesRegex(SourceValidationError, "缺少已提交文件"):
            self.validate()

    def test_ignored_extra_file_fails(self):
        self.put(".gitignore", "ignored.txt\n")
        self.update_manifest()
        self.put("ignored.txt", "Ignored but actual\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        with self.assertRaisesRegex(SourceValidationError, "未跟踪或忽略文件"):
            self.validate()

    def test_wrong_directory_or_txt_count_fails(self):
        dirs = self.manifest.directories
        with self.assertRaisesRegex(SourceValidationError, "文件数不符"):
            self.validate(manifest=replace(self.manifest, directories=(replace(dirs[0], files=6), *dirs[1:])))
        with self.assertRaisesRegex(SourceValidationError, "txt 数不符"):
            self.validate(manifest=replace(self.manifest, directories=(dirs[0], replace(dirs[1], txt_files=3), dirs[2])))

    def test_version_and_table_counts_fail(self):
        with self.assertRaisesRegex(SourceValidationError, "数据版本不符"):
            self.validate(manifest=replace(self.manifest, data_version="other-version"))
        tables = self.manifest.tables
        with self.assertRaisesRegex(SourceValidationError, "条目数不符"):
            self.validate(manifest=replace(self.manifest, tables=(replace(tables[0], count=2), *tables[1:])))

    def test_real_multiline_version_preserves_complete_content(self):
        content = (
            "Stream://torappu-data/v079/rel79.0\n"
            "Change:128540 on 2026/11/13\n"
            "VersionControl:79.4.0\n"
        )
        self.put(self.manifest.version_path, content)
        self.update_manifest()
        self.manifest = replace(self.manifest, data_version=BASELINE.data_version)
        metadata = self.validate()
        self.assertEqual(metadata["data_version"], BASELINE.data_version)
        self.assertEqual(metadata["data_version_file"], {
            "path": self.manifest.version_path, "content": content,
        })

    def test_missing_or_invalid_json_fails_explicitly(self):
        target = "zh_CN/gamedata/excel/handbook_info_table.json"
        for content, message in (("{}", "缺少对象字段"),
                                 ('{"handbookDict": []}', "必须是 JSON 对象"),
                                 ("{invalid", "读取源文件失败")):
            with self.subTest(content=content):
                self.put(target, content)
                self.update_manifest()
                with self.assertRaisesRegex(SourceValidationError, message):
                    self.validate()

    def test_symlink_is_rejected_without_reading_target(self):
        target = self.root / "outside"
        target.write_text("Outside source\n", encoding="utf-8")
        (self.source / "link").symlink_to(target)
        self.update_manifest()
        with self.assertRaisesRegex(SourceValidationError, "普通文件"):
            self.validate()

    def test_cli_verify_only_and_exclusive_metadata_output(self):
        code, stdout, stderr = self.cli()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["inventory_entries"], 11)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["source"])
        output = self.root / "metadata.json"
        code, _, stderr = self.cli("--output", str(output))
        self.assertEqual((code, stderr), (0, ""))
        record = output.read_bytes()
        self.assertEqual(len(json.loads(record)["inventory"]), 11)
        code, _, stderr = self.cli("--output", str(output))
        self.assertEqual(code, 1)
        self.assertIn("拒绝覆盖", stderr)
        self.assertEqual(output.read_bytes(), record)

    def test_cli_failure_does_not_create_output_and_uses_fixed_baseline(self):
        output = self.root / "metadata.json"
        code, _, stderr = self.cli("--output", str(output), fixture=False)
        self.assertEqual(code, 1)
        self.assertIn(BASELINE.commit, stderr)
        self.assertFalse(output.exists())
        code, _, stderr = self.cli("--output", str(self.source / "metadata.json"))
        self.assertEqual(code, 1)
        self.assertIn("checkout 之外", stderr)
        self.assertFalse((self.source / "metadata.json").exists())


if __name__ == "__main__":
    unittest.main()
