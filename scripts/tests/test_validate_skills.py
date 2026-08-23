import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "validate_skills.py"
SPEC = importlib.util.spec_from_file_location("validate_skills", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"cannot load validator module from {MODULE_PATH}")
VALIDATOR = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = VALIDATOR
SPEC.loader.exec_module(VALIDATOR)


class ValidateSkillsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write(self, relative_path: str, content: str = "") -> Path:
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def write_skill(
        self,
        directory: str,
        name: str,
        description: str,
        body: str = "Follow the workflow.",
    ) -> Path:
        return self.write(
            f"skills/{directory}/SKILL.md",
            (
                "---\n"
                f"name: {name}\n"
                f"description: {description}\n"
                "---\n\n"
                f"{body}\n"
            ),
        )

    def findings(self):
        return VALIDATOR.validate_repository(self.root)

    def rules(self) -> set[str]:
        return {item.rule for item in self.findings()}

    def test_empty_repository_is_valid(self):
        self.assertEqual(self.findings(), [])

    def test_valid_skill_has_no_findings(self):
        self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
        self.assertEqual(self.findings(), [])

    def test_name_must_match_directory(self):
        self.write_skill("demo-skill", "other-name", "Use when testing demos.")
        self.assertIn("skill_name_mismatch", self.rules())

    def test_duplicate_skill_names_are_reported(self):
        self.write_skill("first-skill", "shared-name", "Use when testing demos.")
        self.write_skill("second-skill", "shared-name", "Use when testing demos.")
        self.assertIn("duplicate_skill_name", self.rules())

    def test_missing_required_frontmatter_is_reported(self):
        self.write("skills/demo-skill/SKILL.md", "---\nname: demo-skill\n---\n")
        self.assertIn("invalid_frontmatter", self.rules())

    def test_missing_markdown_reference_is_reported(self):
        self.write_skill(
            "demo-skill",
            "demo-skill",
            "Use when testing demos.",
            body="Read [guide](references/guide.md).",
        )
        self.assertIn("missing_local_reference", self.rules())

    def test_existing_markdown_reference_is_valid(self):
        self.write_skill(
            "demo-skill",
            "demo-skill",
            "Use when testing demos.",
            body="Read [guide](references/guide.md#section).",
        )
        self.write("skills/demo-skill/references/guide.md", "# Section\n")
        self.assertEqual(self.findings(), [])

    def test_generated_artifact_is_reported(self):
        self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
        self.write("skills/demo-skill/scripts/__pycache__/module.pyc", "cache")
        self.assertIn("generated_artifact", self.rules())

    def test_ignored_untracked_cache_is_not_reported_in_git_repository(self):
        subprocess.run(
            ["git", "init", "-q"],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
        )
        self.write(".gitignore", "__pycache__/\n*.pyc\n")
        self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
        self.write("skills/demo-skill/scripts/__pycache__/module.pyc", "cache")
        self.assertEqual(self.findings(), [])

    def test_secret_value_is_redacted(self):
        self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
        secret = (
            "github"
            + "_pat_"
            + "0123456789abcd"
            + "efghijklmnop"
        )
        self.write("skills/demo-skill/example.txt", f"token={secret}\n")
        findings = self.findings()
        self.assertIn("secret_signature", {item.rule for item in findings})
        rendered = "\n".join(item.message for item in findings)
        self.assertNotIn(secret, rendered)
        self.assertIn("value redacted", rendered)

    def test_private_key_header_is_reported(self):
        self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
        header = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
        self.write(
            "skills/demo-skill/key.txt",
            f"{header}\nnot-a-real-key\n",
        )
        self.assertIn("secret_signature", self.rules())

    def test_personal_absolute_path_is_reported(self):
        self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
        personal_path = "/" + "Users/example/private/file"
        self.write("skills/demo-skill/note.txt", f"path={personal_path}\n")
        self.assertIn("personal_path", self.rules())

    def test_hardcoded_login_is_reported(self):
        self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
        identifier_field = "USER" + "NAME"
        self.write(
            "skills/demo-skill/config.py",
            f'{identifier_field} = "account-owner"\n',
        )
        self.assertIn("personal_identifier", self.rules())

    def test_high_entropy_quoted_value_is_reported(self):
        self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
        high_entropy_value = (
            "aB3dE5fG7hJ9kL2m"
            + "N4pQ6rS8tV0xY1zC"
        )
        self.write(
            "skills/demo-skill/config.py",
            f'SESSION_VALUE = "{high_entropy_value}"\n',
        )
        self.assertIn("high_entropy_token", self.rules())

    def test_public_url_and_market_symbols_are_allowed(self):
        self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
        self.write(
            "skills/demo-skill/config.py",
            'BASE_URL = "https://fapi.binance.com"\nSYMBOL = "BTCUSDT"\n',
        )
        self.assertEqual(self.findings(), [])


if __name__ == "__main__":
    unittest.main()
