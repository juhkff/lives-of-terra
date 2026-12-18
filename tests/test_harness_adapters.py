"""Check the remaining root imports without installing the clients."""

from pathlib import Path
import unittest


class HarnessAdapters(unittest.TestCase):
    def test_instruction_paths(self):
        root = Path(__file__).resolve().parents[1]
        self.assertTrue((root / 'AGENTS.md').is_file())
        for name in ('CLAUDE.md', 'GEMINI.md'):
            directive = (root / name).read_text(encoding='utf-8').strip()
            self.assertIn(directive, ('@AGENTS.md', '@./AGENTS.md'))
