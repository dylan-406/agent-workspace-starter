import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "inventory.py"


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "workspace"
        shutil.copytree(
            REPO,
            self.root,
            symlinks=True,
            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"),
        )

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(self.root), *args],
            cwd=str(self.base),
            text=True,
            capture_output=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def report(self, *args):
        result = self.run_cli("--json", *args)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(result.returncode, 0 if data["ok"] else 1)
        return data

    def write(self, rel, content):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def append(self, rel, content):
        path = self.root / rel
        with path.open("a", encoding="utf-8") as handle:
            handle.write(content)

    def replace(self, rel, old, new):
        path = self.root / rel
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new), encoding="utf-8")

    def assertFinding(self, code, path=None, severity="error"):
        data = self.report()
        matches = [
            f for f in data["findings"]
            if f["code"] == code
            and (path is None or f["path"] == path)
            and f["severity"] == severity
        ]
        self.assertTrue(matches, f"missing {severity} {code}: {data['findings']}")
        if severity == "error":
            self.assertFalse(data["ok"])
        return data

    def skill(self, name="incident-review", route=False):
        self.write(
            f"skills/{name}/SKILL.md",
            f"---\nname: {name}\ndescription: Review an incident.\n---\n\n# Incident review\n\nCollect the timeline.\n",
        )
        if route:
            self.replace(
                "AGENTS.md",
                "<!-- skills:end -->",
                f"| [{name}](skills/{name}/SKILL.md) | Reviewing an incident |\n<!-- skills:end -->",
            )

    def test_starter_is_clean(self):
        result = self.run_cli("--strict")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "OK: 3 skills, 4 symlinks, 0 errors, 0 warnings")

    def test_json_report(self):
        data = self.report("--strict")
        self.assertEqual(data["skills"], ["doc-sync", "release-check", "writing-voice"])
        self.assertEqual(data["findings"], [])
        self.assertTrue(data["strict"])

    def test_default_root_is_independent_of_working_directory(self):
        result = subprocess.run(
            [sys.executable, str(self.root / "scripts" / "inventory.py"), "--strict"],
            cwd=str(self.base),
            text=True,
            capture_output=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_invalid_root_returns_two(self):
        result = self.run_cli("--root", str(self.base / "absent"), "--json")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(json.loads(result.stdout)["ok"])

    def test_unknown_option_returns_two(self):
        self.assertEqual(self.run_cli("--unknown").returncode, 2)

    def test_missing_rules(self):
        (self.root / "AGENTS.md").unlink()
        self.assertFinding("missing-file", "AGENTS.md")
        self.assertFinding("broken-symlink", "CLAUDE.md")

    def test_broken_markdown_reference(self):
        self.append("AGENTS.md", "\nSee [missing](docs/missing.md).\n")
        self.assertFinding("broken-reference", "AGENTS.md")

    def test_broken_inline_reference(self):
        self.append("AGENTS.md", "\nRun `scripts/missing.py`.\n")
        self.assertFinding("broken-reference", "AGENTS.md")

    def test_broken_reference_definition(self):
        self.append("AGENTS.md", "\n[missing]: docs/missing.md\n")
        self.assertFinding("broken-reference", "AGENTS.md")

    def test_reference_case_must_match(self):
        self.append("AGENTS.md", "\nSee [readme](readme.md).\n")
        self.assertFinding("broken-reference", "AGENTS.md")

    def test_reference_cannot_escape_root(self):
        self.append("AGENTS.md", "\nSee [outside](../outside.md).\n")
        self.assertFinding("outside-root", "AGENTS.md")

    def test_external_links_and_fenced_examples_are_ignored(self):
        self.append(
            "AGENTS.md",
            "\nSee [site](https://example.com).\n\n```md\n[example](docs/missing.md)\n```\n",
        )
        self.assertTrue(self.report("--strict")["ok"])

    def test_missing_anchor_is_warning(self):
        self.append("AGENTS.md", "\nSee [section](README.md#no-such-heading).\n")
        self.assertFinding("missing-anchor", "AGENTS.md", "warning")

    def test_undocumented_skill(self):
        self.skill()
        self.assertFinding("undocumented-skill", "skills/incident-review")

    def test_new_routed_skill_passes(self):
        self.skill(route=True)
        self.assertTrue(self.report("--strict")["ok"])

    def test_route_to_removed_skill(self):
        shutil.rmtree(self.root / "skills" / "doc-sync")
        self.assertFinding("missing-skill", "AGENTS.md")

    def test_duplicate_route(self):
        row = "| [doc-sync](skills/doc-sync/SKILL.md) | A code or configuration change affects documentation |"
        self.replace("AGENTS.md", row, row + "\n" + row)
        self.assertFinding("duplicate-route", "AGENTS.md")

    def test_missing_routing_markers(self):
        self.replace("AGENTS.md", "<!-- skills:start -->", "")
        self.assertFinding("routing-table", "AGENTS.md")

    def test_missing_skill_file(self):
        (self.root / "skills" / "doc-sync" / "SKILL.md").unlink()
        self.assertFinding("missing-file", "skills/doc-sync/SKILL.md")

    def test_missing_frontmatter(self):
        self.write("skills/doc-sync/SKILL.md", "# Documentation sync\n")
        self.assertFinding("frontmatter", "skills/doc-sync/SKILL.md")

    def test_unterminated_frontmatter(self):
        self.write("skills/doc-sync/SKILL.md", "---\nname: doc-sync\n")
        self.assertFinding("frontmatter", "skills/doc-sync/SKILL.md")

    def test_duplicate_frontmatter_field(self):
        self.replace("skills/doc-sync/SKILL.md", "name: doc-sync", "name: doc-sync\nname: doc-sync")
        self.assertFinding("frontmatter", "skills/doc-sync/SKILL.md")

    def test_missing_description(self):
        self.write("skills/doc-sync/SKILL.md", "---\nname: doc-sync\n---\n\n# Documentation sync\n")
        self.assertFinding("frontmatter", "skills/doc-sync/SKILL.md")

    def test_skill_name_mismatch(self):
        self.replace("skills/doc-sync/SKILL.md", "name: doc-sync", "name: other-skill")
        self.assertFinding("skill-name-mismatch", "skills/doc-sync/SKILL.md")

    def test_invalid_skill_directory_name(self):
        self.skill(name="Bad_Name", route=True)
        self.assertFinding("invalid-skill-name", "skills/Bad_Name")

    def test_empty_skill_body(self):
        self.write("skills/doc-sync/SKILL.md", "---\nname: doc-sync\ndescription: Sync docs.\n---\n")
        self.assertFinding("empty-skill", "skills/doc-sync/SKILL.md")

    def test_supported_frontmatter_variants(self):
        for description in (
            '"Sync docs: keep them current."',
            "'Sync the team''s docs.'",
            "|-\n  Sync docs.\n  Keep them current.",
            ">\n  Sync docs.\n  Keep them current.",
        ):
            with self.subTest(description=description):
                self.write(
                    "skills/doc-sync/SKILL.md",
                    f"---\nname: doc-sync\ndescription: {description}\n---\n\n# Documentation sync\n",
                )
                self.assertTrue(self.report("--strict")["ok"])

    def test_invalid_frontmatter_syntax(self):
        for description in ("[one, two]", '"unterminated', "Sync docs: now", "true"):
            with self.subTest(description=description):
                self.write(
                    "skills/doc-sync/SKILL.md",
                    f"---\nname: doc-sync\ndescription: {description}\n---\n\n# Documentation sync\n",
                )
                self.assertFinding("frontmatter", "skills/doc-sync/SKILL.md")

    def test_unknown_frontmatter_field(self):
        self.replace("skills/doc-sync/SKILL.md", "name: doc-sync", "name: doc-sync\nowner: team")
        self.assertFinding("unknown-field", "skills/doc-sync/SKILL.md", "warning")

    def test_copied_adapter(self):
        path = self.root / "CLAUDE.md"
        path.unlink()
        shutil.copyfile(self.root / "AGENTS.md", path)
        self.assertFinding("copied-adapter", "CLAUDE.md")

    def test_missing_adapter(self):
        (self.root / ".claude" / "skills").unlink()
        self.assertFinding("missing-adapter", ".claude/skills")

    def test_wrong_adapter_target(self):
        path = self.root / "CLAUDE.md"
        path.unlink()
        path.symlink_to("README.md")
        self.assertFinding("wrong-symlink", "CLAUDE.md")

    def test_broken_symlink(self):
        (self.root / "broken").symlink_to("missing")
        self.assertFinding("broken-symlink", "broken")

    def test_cyclic_symlink(self):
        (self.root / "loop").symlink_to("loop")
        self.assertFinding("broken-symlink", "loop")

    def test_external_symlink(self):
        outside = self.base / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        (self.root / "external").symlink_to("../outside.txt")
        self.assertFinding("outside-root", "external")

    def test_absolute_symlink(self):
        (self.root / "absolute").symlink_to(self.root / "AGENTS.md")
        self.assertFinding("absolute-symlink", "absolute")

    def test_undeclared_internal_symlink(self):
        (self.root / "alias.md").symlink_to("AGENTS.md")
        self.assertFinding("undocumented-symlink", "alias.md")

    def test_orphaned_file_and_strict_mode(self):
        self.write("skills/doc-sync/references/unused.md", "# Unused\n")
        data = self.assertFinding("orphaned-file", "skills/doc-sync/references/unused.md", "warning")
        self.assertTrue(data["ok"])
        self.assertFalse(self.report("--strict")["ok"])

    def test_nested_skill(self):
        self.write("skills/doc-sync/nested/SKILL.md", "# Nested\n")
        self.assertFinding("nested-skill", "skills/doc-sync/nested/SKILL.md")

    def test_unexpected_file_in_skills(self):
        self.write("skills/notes.txt", "notes\n")
        self.assertFinding("unexpected-skill-entry", "skills/notes.txt")

    def test_private_content_is_reported_without_echoing_value(self):
        private = "/" + "Users" + "/sample-person/project"
        email = "person" + "@" + "private.invalid"
        token = "gh" + "p_" + "a" * 36
        self.write("notes.txt", f"{private}\n{email}\n{token}\n")
        result = self.run_cli("--json")
        self.assertEqual(result.returncode, 1)
        codes = {f["code"] for f in json.loads(result.stdout)["findings"]}
        self.assertTrue({"home-path", "email-address", "access-token"}.issubset(codes))
        for value in (private, email, token):
            self.assertNotIn(value, result.stdout)

    def test_environment_file(self):
        self.write(".env", "PLACEHOLDER=value\n")
        self.assertFinding("sensitive-file", ".env")

    def test_invalid_utf8(self):
        (self.root / "skills" / "doc-sync" / "SKILL.md").write_bytes(b"\xff\xfe")
        self.assertFinding("invalid-encoding", "skills/doc-sync/SKILL.md")

    def test_large_rules_warning(self):
        self.append("AGENTS.md", "\n" * 121)
        self.assertFinding("rules-too-large", "AGENTS.md", "warning")

    def test_check_is_read_only_and_deterministic(self):
        self.write("skills/doc-sync/references/unused.md", "# Unused\n")

        def snapshot():
            result = {}
            for current, dirs, files in os.walk(self.root):
                for name in dirs + files:
                    path = Path(current) / name
                    rel = path.relative_to(self.root).as_posix()
                    if path.is_symlink():
                        result[rel] = ("link", os.readlink(path))
                    elif path.is_file():
                        result[rel] = ("file", path.read_bytes())
            return result

        before = snapshot()
        first = self.run_cli("--json", "--strict")
        second = self.run_cli("--json", "--strict")
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(first.returncode, second.returncode)
        self.assertEqual(before, snapshot())

    def test_readme_drift_example(self):
        path = self.root / "CLAUDE.md"
        path.unlink()
        shutil.copyfile(self.root / "AGENTS.md", path)
        self.skill()
        result = self.run_cli("--strict")
        self.assertEqual(result.returncode, 1)
        readme = (self.root / "README.md").read_text(encoding="utf-8")
        self.assertIn(result.stdout.strip(), readme)

    def test_readme_json_example(self):
        result = self.run_cli("--json", "--strict")
        readme = (self.root / "README.md").read_text(encoding="utf-8")
        self.assertIn(result.stdout.strip(), readme)


if __name__ == "__main__":
    unittest.main()
