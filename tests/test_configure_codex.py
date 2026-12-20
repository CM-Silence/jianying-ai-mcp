import tempfile
import tomllib
import unittest
from pathlib import Path

from configure_codex import SKILL, register


class CodexInstallTests(unittest.TestCase):
    def test_runtime_version_matches_project_and_locked_package(self):
        from jianying_ai_mcp import __version__

        root = Path(__file__).resolve().parents[1]
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf8"))["project"]
        packages = tomllib.loads((root / "uv.lock").read_text(encoding="utf8"))["package"]
        self.assertEqual(__version__, project["version"])
        self.assertEqual([p["version"] for p in packages if p["name"] == project["name"]], [__version__])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = root / "repo" / SKILL
        self.source.mkdir(parents=True)
        (self.source / "SKILL.md").write_text("v1")
        self.skills = root / "skills"
        self.config = root / "config.toml"
        self.original = '# personal\n[mcp_servers.other]\ncommand = "keep"\n'
        self.config.write_text(self.original)
        self.snippet = '[mcp_servers.jianying-ai]\ncommand = "test"\n[mcp_servers.jianying-ai.env]\nA = "B"\n'

    def install(self):
        return register(self.config, self.skills, self.source, self.snippet)

    def test_first_install_repeat_and_upgrade(self):
        first = self.install()
        self.assertEqual(Path(first["backups"][0]).read_text(), self.original)
        self.assertTrue(self.config.read_text().startswith(self.original))
        self.assertEqual(self.install()["backups"], [])
        self.snippet = self.snippet.replace('"test"', '"next"')
        (self.source / "SKILL.md").write_text("v2")
        self.assertEqual(len(self.install()["backups"]), 2)
        self.assertEqual((self.skills / SKILL / "SKILL.md").read_text(), "v2")
        entries = tomllib.loads(self.config.read_text())["mcp_servers"]
        self.assertEqual(entries["other"]["command"], "keep")
        self.assertEqual(entries["jianying-ai"], {"command": "next", "env": {"A": "B"}})

    def test_custom_server_or_invalid_config_does_not_touch_skill(self):
        for text in ('[mcp_servers.jianying-ai]\ncommand="mine"', "[invalid"):
            self.config.write_text(text)
            with self.assertRaises(ValueError):
                self.install()
            self.assertEqual(self.config.read_text(), text)
            self.assertFalse(self.skills.exists())

    def test_local_skill_edits_are_preserved(self):
        self.install()
        custom = self.skills / SKILL / "SKILL.md"
        custom.write_text("custom")
        self.snippet = self.snippet.replace('"test"', '"next"')
        before = self.config.read_bytes()
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual(custom.read_text(), "custom")
        self.assertEqual(self.config.read_bytes(), before)
