# Agent workspace starter

A small, shared workspace for instructions and skills used by Claude Code, Codex, and other CLI coding agents.

## Problem

When each coding agent has its own copy of your rules and skills, those copies drift apart. One agent follows an old instruction, another loads a skill that was renamed, and a third never sees a new procedure. This repository keeps one copy of each rule and skill, and a deterministic check fails when the workspace becomes inconsistent.

## Architecture

- [AGENTS.md](AGENTS.md) is the single source of truth for shared rules and maps tasks to skills.
- `skills/` contains one directory per procedure. Each directory has a `SKILL.md` with YAML frontmatter and can include supporting files under `references/`.
- Relative symlinks expose the same files to different tools. There is no synchronization step.
- [scripts/inventory.py](scripts/inventory.py) checks the workspace offline and reports drift. It never changes files.

```text
agent-workspace-starter/
├── AGENTS.md                  Shared rules and skill routing
├── CLAUDE.md -> AGENTS.md     Claude Code entry point
├── GEMINI.md -> AGENTS.md     Gemini CLI entry point
├── skills/                    Shared skills
│   ├── doc-sync/
│   ├── release-check/
│   └── writing-voice/
├── .claude/skills -> ../skills
├── .agents/skills -> ../skills
├── scripts/inventory.py       Drift checker
├── tests/test_inventory.py
└── .github/workflows/ci.yml
```

Open the repository root in Claude Code or Codex. For Gemini CLI, the included `GEMINI.md` points to the same rules. Other CLI agents can be configured to read `AGENTS.md` and `skills/`. A symlink only makes a file available; confirm that your tool and its version load that location.

## Quickstart

Requires Python 3.9 or later on Linux or macOS. No packages need to be installed.

From the root of a checkout:

```sh
python3 scripts/inventory.py --strict
python3 -m unittest discover -s tests -v
```

To start a new project from this checkout, run the following from the directory containing `agent-workspace-starter`. The destination must not already exist.

```sh
python3 -c 'import shutil; shutil.copytree("agent-workspace-starter", "my-workspace", symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))'
cd my-workspace
git init
python3 scripts/inventory.py --strict
```

Edit `AGENTS.md` to match your working rules. If an existing project already has agent instructions, merge the files manually and preserve the symlinks.

## Example output

A consistent workspace:

```text
$ python3 scripts/inventory.py --strict
OK: 3 skills, 4 symlinks, 0 errors, 0 warnings
```

If `CLAUDE.md` is replaced with a separate copy and a skill is added without a routing entry:

```text
ERROR [copied-adapter] CLAUDE.md: replace this separate entry with a symlink to 'AGENTS.md'
ERROR [undocumented-skill] skills/incident-review: skill is not listed in the AGENTS.md routing table
DRIFT: 4 skills, 3 symlinks, 2 errors, 0 warnings
```

JSON output from a consistent workspace:

```sh
python3 scripts/inventory.py --json --strict
```

```json
{
  "ok": true,
  "strict": true,
  "summary": {
    "skills": 3,
    "symlinks": 4,
    "errors": 0,
    "warnings": 0
  },
  "skills": [
    "doc-sync",
    "release-check",
    "writing-voice"
  ],
  "findings": []
}
```

## Adding or removing a skill

1. Create `skills/<skill-name>/SKILL.md`. Use a lowercase name with hyphens between words.
2. Add frontmatter and instructions:

```markdown
---
name: incident-review
description: Review an incident and record its cause and follow-up actions.
---

# Incident review

1. Collect the timeline.
2. Separate observed facts from possible causes.
3. Record follow-up actions.
```

3. Add a row between the `skills:start` and `skills:end` markers in `AGENTS.md`:

```markdown
| [incident-review](skills/incident-review/SKILL.md) | Reviewing an incident |
```

4. Link any supporting files from the skill, then run the checker.

To remove a skill, delete its directory and its routing entry, then fix any remaining references reported by the checker.

The frontmatter checker supports a limited YAML subset: plain or quoted single-line strings, `|` and `>` text blocks, and a one-level `metadata` mapping. Unsupported syntax is reported as an error rather than silently ignored.

## Checker behavior

| Check | Result when it fails |
| --- | --- |
| Local Markdown links and recognized inline paths exist and stay inside the workspace | Error |
| Every skill has valid frontmatter, a matching name, and a non-empty body | Error |
| Every skill appears exactly once in the routing table, and every route points to a skill | Error |
| Tool adapters are the expected relative symlinks; no broken, external, or undeclared symlinks | Error |
| Text files contain no detected credentials, absolute home paths, or non-example email addresses | Error |
| Supporting skill files are reachable from their skill | Warning |
| Markdown heading anchors exist | Warning |
| `AGENTS.md` stays within 120 lines and 8 KiB | Warning |
| Frontmatter uses only recognized fields | Warning |

Use `--strict` to fail on warnings as well as errors. Use `--root PATH` to check another workspace with the same layout.

Exit codes:

- `0`: no errors, and no warnings when `--strict` is set.
- `1`: drift detected.
- `2`: invalid command-line usage or workspace root.

Findings are sorted, so repeated runs on the same files produce the same output. Fenced code blocks are ignored when checking references. Inline code is checked only when it contains a single recognized workspace path.

The content scan is a basic safeguard, not a complete privacy audit. Review files manually before publishing. Windows checkouts require symlink support; checkouts that convert symlinks into plain files will fail the adapter checks.

To add another tool adapter, declare it in `ADAPTERS` in `scripts/inventory.py`, create the relative symlink, and document it here.

## Continuous integration

[The CI workflow](.github/workflows/ci.yml) runs the strict checker and the test suite on Linux and macOS with Python 3.10 and 3.13.

## License

[MIT](LICENSE)
