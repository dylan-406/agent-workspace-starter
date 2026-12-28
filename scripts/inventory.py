#!/usr/bin/env python3
"""Check a shared agent workspace for drift. Read-only, offline, standard library only."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

# Every tool-specific entry point must be a relative symlink to the shared source.
ADAPTERS = {
    "CLAUDE.md": "AGENTS.md",
    "GEMINI.md": "AGENTS.md",
    ".claude/skills": "../skills",
    ".agents/skills": "../skills",
}

IGNORED_DIRS = {".git", "__pycache__"}
IGNORED_FILES = {".DS_Store"}
MAX_RULES_LINES = 120
MAX_RULES_BYTES = 8192
NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*):(?:[ \t]+(.*)|[ \t]*)$")
INLINE_LINK_RE = re.compile(
    r"!?\[(?:[^\]\n]*)\]\(\s*(<[^>\n]+>|[^\s)]+)(?:\s+[\"'][^\n]*?[\"'])?\s*\)"
)
REF_DEF_RE = re.compile(r"^\s{0,3}\[[^\]\n]+\]:\s*(<[^>\n]+>|\S+)")
CODE_RE = re.compile(r"(`+)(.+?)\1")
ROOT_PREFIXES = ("skills/", "scripts/", "tests/", "docs/", ".github/", ".claude/", ".agents/")
ROOT_FILES = {"AGENTS.md", "README.md", "CLAUDE.md", "GEMINI.md", "LICENSE", ".gitignore"}
ROUTE_START = "<!-- skills:start -->"
ROUTE_END = "<!-- skills:end -->"
ALLOWED_FIELDS = {
    "name", "description", "license", "compatibility", "metadata",
    "allowed-tools", "disable-model-invocation", "user-invocable",
}

PRIVATE_PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")),
    ("access-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[A-Z0-9]{16})\b")),
    ("home-path", re.compile(r"(?<![\w.])/(?:Users|home)/[A-Za-z0-9._-]+")),
]
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    severity: str
    code: str
    message: str


def inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def parse_scalar(raw: str) -> str:
    """Parse a single-line YAML string from the supported frontmatter subset."""
    value = raw.strip()
    if not value:
        return ""
    if value.startswith('"'):
        try:
            parsed, end = json.JSONDecoder().raw_decode(value)
        except ValueError as exc:
            raise ValueError("invalid double-quoted string") from exc
        rest = value[end:].strip()
        if rest and not rest.startswith("#"):
            raise ValueError("unexpected text after quoted string")
        if not isinstance(parsed, str):
            raise ValueError("expected a string")
        return parsed
    if value.startswith("'"):
        match = re.fullmatch(r"'((?:[^']|'')*)'\s*(?:#.*)?", value)
        if not match:
            raise ValueError("invalid single-quoted string")
        return match.group(1).replace("''", "'")
    value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
    if value.startswith(("#", "[", "{", "&", "*", "!", "%", "@", "`", "|", ">")):
        raise ValueError("unsupported YAML syntax; quote the value")
    if value in ("-", "?") or value.startswith(("- ", "? ")):
        raise ValueError("unsupported YAML syntax; quote the value")
    if re.search(r":(?:\s|$)", value):
        raise ValueError("colon followed by whitespace requires a quoted value")
    return value


def parse_frontmatter(text: str) -> tuple[dict, list[tuple[int, str]]]:
    """Return fields and errors for the documented YAML subset."""
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        return {}, [(1, "missing opening frontmatter delimiter")]
    end = next((i for i in range(1, len(lines)) if lines[i] == "---"), None)
    if end is None:
        return {}, [(1, "missing closing frontmatter delimiter")]

    fields: dict = {}
    errors: list[tuple[int, str]] = []
    i = 1
    while i < end:
        line = lines[i]
        number = i + 1
        i += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = KEY_RE.match(line)
        if not match:
            errors.append((number, "expected a top-level 'key: value' entry"))
            continue
        key, raw = match.group(1), (match.group(2) or "").strip()
        if key in fields:
            errors.append((number, f"duplicate frontmatter field '{key}'"))

        block: list[tuple[int, str]] = []
        while i < end and (not lines[i].strip() or lines[i][0] in " \t"):
            block.append((i + 1, lines[i]))
            i += 1
        while block and not block[-1][1].strip():
            block.pop()

        try:
            if any("\t" in content[: len(content) - len(content.lstrip())] for _, content in block):
                raise ValueError("tabs are not supported for indentation")
            if key == "metadata":
                if raw == "{}" and not block:
                    fields[key] = {}
                    continue
                if raw or not block:
                    raise ValueError("metadata must be an indented mapping of strings")
                metadata = {}
                indent = None
                for child_number, content in block:
                    if not content.strip() or content.lstrip().startswith("#"):
                        continue
                    depth = len(content) - len(content.lstrip(" "))
                    if indent is None:
                        indent = depth
                    child = KEY_RE.match(content.strip())
                    if depth != indent or not child:
                        raise ValueError(f"invalid metadata entry on line {child_number}")
                    child_key = child.group(1)
                    if child_key in metadata:
                        raise ValueError(f"duplicate metadata field '{child_key}'")
                    metadata[child_key] = parse_scalar(child.group(2) or "")
                fields[key] = metadata
            elif raw in {"|", "|-", "|+", ">", ">-", ">+"}:
                if not block:
                    fields[key] = ""
                    continue
                indent = len(block[0][1]) - len(block[0][1].lstrip(" "))
                parts = []
                for child_number, content in block:
                    if content.strip() and len(content) - len(content.lstrip(" ")) < indent:
                        raise ValueError(f"inconsistent block indentation on line {child_number}")
                    parts.append(content[indent:] if content.strip() else "")
                if raw.startswith(">"):
                    paragraphs = "\n".join(parts).split("\n\n")
                    value = "\n".join(" ".join(p.splitlines()) for p in paragraphs)
                else:
                    value = "\n".join(parts)
                fields[key] = value if raw.endswith("-") else value + "\n"
            else:
                if block:
                    raise ValueError("unexpected indented content; use a '>' or '|' block")
                fields[key] = parse_scalar(raw)
        except ValueError as exc:
            errors.append((number, f"{key}: {exc}"))
    return fields, errors


def markdown_lines(text: str) -> list[tuple[int, str]]:
    """Return lines outside fenced code blocks."""
    result = []
    fence = ""
    for number, line in enumerate(text.splitlines(), 1):
        match = re.match(r"^\s{0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not match.group(2).strip():
                fence = ""
            continue
        if match:
            fence = match.group(1)
            continue
        result.append((number, line))
    return result


def headings(text: str) -> set[str]:
    found: set[str] = set()
    counts: dict[str, int] = {}
    for _, line in markdown_lines(text):
        match = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if not match:
            continue
        title = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", match.group(1))
        slug = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
        count = counts.get(slug, 0)
        counts[slug] = count + 1
        found.add(slug if count == 0 else f"{slug}-{count}")
    return found


class Inventory:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.findings: set[Finding] = set()
        self.files: list[str] = []
        self.links: list[str] = []
        self.cache: dict[str, str | None] = {}
        self.edges: dict[str, set[str]] = {}
        self.skills: list[str] = []

    def add(self, code: str, path: str, message: str, line: int = 0, severity: str = "error") -> None:
        self.findings.add(Finding(path, line, severity, code, message))

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def walk(self) -> None:
        def on_error(exc: OSError) -> None:
            self.add("unreadable", ".", f"cannot scan directory: {exc.strerror}")

        for current, dirs, files in os.walk(self.root, followlinks=False, onerror=on_error):
            base = Path(current)
            kept = []
            for name in sorted(dirs):
                path = base / name
                if path.is_symlink():
                    self.links.append(self.rel(path))
                elif name not in IGNORED_DIRS:
                    kept.append(name)
            dirs[:] = kept
            for name in sorted(files):
                path = base / name
                if path.is_symlink():
                    self.links.append(self.rel(path))
                elif name not in IGNORED_FILES:
                    self.files.append(self.rel(path))
        self.files.sort()
        self.links.sort()

    def read(self, rel: str) -> str | None:
        if rel in self.cache:
            return self.cache[rel]
        path = self.root / rel
        content = None
        try:
            resolved = path.resolve()
            if not inside(resolved, self.root):
                self.add("outside-root", rel, "file resolves outside the workspace")
            elif not path.is_file():
                self.add("missing-file", rel, "required file is missing or is not a regular file")
            else:
                content = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            self.add("invalid-encoding", rel, "file is not valid UTF-8")
        except (OSError, RuntimeError) as exc:
            self.add("unreadable", rel, f"cannot read file ({type(exc).__name__})")
        self.cache[rel] = content
        return content

    def check_links(self) -> None:
        for rel in self.links:
            path = self.root / rel
            try:
                target = os.readlink(path)
            except OSError:
                self.add("unreadable", rel, "cannot read symlink")
                continue
            if os.path.isabs(target):
                self.add("absolute-symlink", rel, "symlink must use a relative target")
            try:
                resolved = path.resolve()
                exists = path.exists()
            except (OSError, RuntimeError):
                resolved = None
                exists = False
            if resolved is not None and not inside(resolved, self.root):
                self.add("outside-root", rel, "symlink points outside the workspace")
            elif not exists:
                self.add("broken-symlink", rel, "symlink is broken or cyclic")
            if rel not in ADAPTERS:
                self.add("undocumented-symlink", rel, "symlink is not a declared tool adapter")
            elif target != ADAPTERS[rel]:
                self.add("wrong-symlink", rel, f"expected symlink target '{ADAPTERS[rel]}'")

        for rel, target in ADAPTERS.items():
            path = self.root / rel
            if not path.is_symlink():
                if path.exists():
                    self.add("copied-adapter", rel, f"replace this separate entry with a symlink to '{target}'")
                else:
                    self.add("missing-adapter", rel, f"missing symlink to '{target}'")

    def exact_exists(self, path: Path) -> bool:
        """Check existence with case-sensitive component matching on every platform."""
        try:
            relative = path.relative_to(self.root)
        except ValueError:
            return False
        current = self.root
        for part in relative.parts:
            try:
                if part not in os.listdir(current):
                    return False
            except OSError:
                return False
            current = current / part
        return current.exists()

    def reference(self, source: str, line: int, raw: str, markdown: bool) -> None:
        target = raw[1:-1] if raw.startswith("<") and raw.endswith(">") else raw
        if markdown:
            if target.startswith("//"):
                return
            try:
                split = urlsplit(target)
            except ValueError:
                self.add("invalid-reference", source, "malformed link", line)
                return
            if split.scheme:
                if len(split.scheme) == 1:
                    self.add("outside-root", source, "absolute local reference is not allowed", line)
                return
            path_text, fragment = unquote(split.path), unquote(split.fragment)
        else:
            path_text, fragment = target, ""

        if not path_text:
            candidate = self.root / source
        else:
            if path_text.startswith(("/", "~")) or "\\" in path_text:
                self.add("outside-root", source, f"reference must be workspace-relative: {path_text}", line)
                return
            if markdown:
                base = (self.root / source).parent
            elif path_text.startswith(ROOT_PREFIXES) or path_text in ROOT_FILES:
                base = self.root
            else:
                base = (self.root / source).parent
            candidate = Path(os.path.normpath(str(base / path_text)))

        if not inside(candidate, self.root):
            self.add("outside-root", source, f"reference leaves the workspace: {path_text}", line)
            return
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError):
            self.add("broken-reference", source, f"cannot resolve reference: {target}", line)
            return
        if not inside(resolved, self.root):
            self.add("outside-root", source, f"reference resolves outside the workspace: {path_text}", line)
            return
        if not self.exact_exists(candidate):
            self.add("broken-reference", source, f"reference does not exist: {target}", line)
            return

        resolved_rel = self.rel(resolved)
        self.edges.setdefault(source, set()).add(resolved_rel)
        if fragment and resolved.is_file() and resolved.suffix.lower() == ".md":
            content = self.read(resolved_rel)
            if content is not None and fragment not in headings(content):
                self.add("missing-anchor", source, f"heading not found: {target}", line, "warning")

    def check_document(self, rel: str) -> None:
        text = self.read(rel)
        if text is None:
            return
        for number, line in markdown_lines(text):
            without_code = CODE_RE.sub("", line)
            for match in INLINE_LINK_RE.finditer(without_code):
                self.reference(rel, number, match.group(1), markdown=True)
            definition = REF_DEF_RE.match(without_code)
            if definition:
                self.reference(rel, number, definition.group(1), markdown=True)
            for match in CODE_RE.finditer(line):
                token = match.group(2).strip()
                if any(char.isspace() for char in token):
                    continue
                if any(char in token for char in "<>*?{}$="):
                    continue
                is_root = token.startswith(ROOT_PREFIXES) or token in ROOT_FILES
                is_local = rel.startswith("skills/") and token.startswith(("references/", "scripts/", "assets/"))
                if is_root or is_local:
                    self.reference(rel, number, token, markdown=False)

    def routes(self, text: str) -> list[str]:
        lines = text.splitlines()
        starts = [i for i, line in enumerate(lines) if line.strip() == ROUTE_START]
        ends = [i for i, line in enumerate(lines) if line.strip() == ROUTE_END]
        if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
            self.add("routing-table", "AGENTS.md", "expected one ordered pair of skill routing markers")
            return []

        routed: list[str] = []
        visible = dict(markdown_lines(text))
        for i in range(starts[0] + 1, ends[0]):
            number = i + 1
            line = visible.get(number, "").strip()
            if not line:
                continue
            if not line.startswith("|") or not line.endswith("|"):
                self.add("routing-table", "AGENTS.md", "expected a Markdown table row", number)
                continue
            cells = [cell.strip() for cell in line[1:-1].split("|")]
            if cells == ["Skill", "Use when"]:
                continue
            if len(cells) == 2 and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
                continue
            match = re.fullmatch(r"\[([^\]]+)\]\(skills/([^/()]+)/SKILL\.md\)", cells[0]) if len(cells) == 2 else None
            if not match:
                self.add("routing-table", "AGENTS.md", "expected a skill link and a usage condition", number)
                continue
            label, name = match.groups()
            if label != name:
                self.add("routing-table", "AGENTS.md", f"route label '{label}' does not match skill '{name}'", number)
            if not cells[1]:
                self.add("routing-table", "AGENTS.md", f"skill '{name}' has no usage condition", number)
            if name in routed:
                self.add("duplicate-route", "AGENTS.md", f"skill '{name}' is listed more than once", number)
            routed.append(name)
            if not (self.root / "skills" / name / "SKILL.md").is_file():
                self.add("missing-skill", "AGENTS.md", f"routed skill '{name}' does not exist", number)
        return routed

    def check_skill(self, name: str) -> None:
        folder = f"skills/{name}"
        rel = f"{folder}/SKILL.md"
        if len(name) > 64 or not NAME_RE.fullmatch(name):
            self.add("invalid-skill-name", folder, "folder name must be lowercase kebab-case, at most 64 characters")
        text = self.read(rel)
        if text is None:
            return
        fields, errors = parse_frontmatter(text)
        for line, message in errors:
            self.add("frontmatter", rel, message, line)

        for key, limit in (("name", 64), ("description", 1024)):
            value = fields.get(key)
            if not isinstance(value, str) or not value.strip():
                self.add("frontmatter", rel, f"required field '{key}' must be a non-empty string")
            else:
                if len(value) > limit:
                    self.add("frontmatter", rel, f"'{key}' exceeds {limit} characters")
                if value.lower() in {"null", "~", "true", "false"} or re.fullmatch(r"[-+]?\d+(?:\.\d+)?", value):
                    self.add("frontmatter", rel, f"'{key}' must be a string; quote literal values")
        if "name" in fields and fields["name"] != name:
            self.add("skill-name-mismatch", rel, f"frontmatter name must match folder '{name}'")
        for key in fields:
            if key not in ALLOWED_FIELDS:
                self.add("unknown-field", rel, f"unrecognized frontmatter field '{key}'", severity="warning")
        for key in ("license", "compatibility", "allowed-tools"):
            if key in fields and (not isinstance(fields[key], str) or not fields[key].strip()):
                self.add("frontmatter", rel, f"optional field '{key}' must be a non-empty string")
        compatibility = fields.get("compatibility")
        if isinstance(compatibility, str) and len(compatibility) > 500:
            self.add("frontmatter", rel, "'compatibility' exceeds 500 characters")

        lines = text.splitlines()
        if lines and lines[0] == "---":
            end = next((i for i in range(1, len(lines)) if lines[i] == "---"), None)
            body = "\n".join(lines[end + 1:]) if end is not None else ""
            if not body.strip():
                self.add("empty-skill", rel, "skill body is empty")
            elif not re.search(r"^# \S", "\n".join(line for _, line in markdown_lines(body)), re.M):
                self.add("skill-heading", rel, "skill body needs a level-one heading")

    def check_skills(self, rules: str | None) -> None:
        shelf = self.root / "skills"
        if shelf.is_symlink() or not shelf.is_dir():
            self.add("missing-skills-dir", "skills", "skills must be a real directory")
            return
        try:
            entries = sorted(shelf.iterdir(), key=lambda p: p.name)
        except OSError:
            self.add("unreadable", "skills", "cannot list skills directory")
            return
        for entry in entries:
            if entry.name in IGNORED_FILES:
                continue
            rel = self.rel(entry)
            if entry.is_symlink():
                continue  # Reported by check_links.
            if not entry.is_dir():
                self.add("unexpected-skill-entry", rel, "expected a skill directory")
                continue
            self.skills.append(entry.name)
            self.check_skill(entry.name)

        routed = self.routes(rules) if rules is not None else []
        for name in self.skills:
            if name not in routed:
                self.add("undocumented-skill", f"skills/{name}", "skill is not listed in the AGENTS.md routing table")

        for rel in self.files:
            parts = PurePosixPath(rel).parts
            if len(parts) > 3 and parts[0] == "skills" and parts[-1] == "SKILL.md":
                self.add("nested-skill", rel, "nested SKILL.md files are not supported")

    def check_orphans(self) -> None:
        # Supporting files must be reachable from their own skill's entry point.
        for name in self.skills:
            start = f"skills/{name}/SKILL.md"
            seen = {start}
            pending = [start]
            while pending:
                current = pending.pop()
                for target in self.edges.get(current, set()):
                    if target not in seen and (target == f"skills/{name}" or target.startswith(f"skills/{name}/")):
                        seen.add(target)
                        pending.append(target)
            for rel in self.files:
                if rel.startswith(f"skills/{name}/") and rel not in seen:
                    self.add("orphaned-file", rel, f"file is not referenced from {start}", severity="warning")

    def check_content(self) -> None:
        for rel in self.files:
            path = self.root / rel
            if path.name == ".env" or (path.name.startswith(".env.") and path.name != ".env.example"):
                self.add("sensitive-file", rel, "environment files must not be stored in the workspace")
            try:
                if not path.is_file():
                    self.add("unsupported-file", rel, "expected a regular file")
                    continue
                data = path.read_bytes()
            except OSError:
                self.add("unreadable", rel, "cannot read file")
                continue
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                if rel.lower().endswith(".md"):
                    self.add("invalid-encoding", rel, "file is not valid UTF-8")
                continue
            for number, line in enumerate(text.splitlines(), 1):
                for code, pattern in PRIVATE_PATTERNS:
                    if pattern.search(line):
                        self.add(code, rel, "possible private information; review this line", number)
                for match in EMAIL_RE.finditer(line):
                    domain = match.group(1).lower()
                    if domain not in {"example.com", "example.org", "example.net"}:
                        self.add("email-address", rel, "email address found; review this line", number)
                if line.rstrip() != line and rel.endswith(".md"):
                    self.add("trailing-whitespace", rel, "trailing whitespace", number, "warning")

    def run(self, strict: bool = False) -> dict:
        self.walk()
        self.check_links()
        rules = self.read("AGENTS.md")
        if rules is not None:
            if len(rules.splitlines()) > MAX_RULES_LINES or len(rules.encode("utf-8")) > MAX_RULES_BYTES:
                self.add("rules-too-large", "AGENTS.md", f"keep shared rules within {MAX_RULES_LINES} lines and {MAX_RULES_BYTES} bytes", severity="warning")
        self.check_skills(rules)
        for rel in self.files:
            if rel.lower().endswith(".md"):
                self.check_document(rel)
        self.check_orphans()
        self.check_content()

        findings = sorted(self.findings)
        errors = sum(f.severity == "error" for f in findings)
        warnings = sum(f.severity == "warning" for f in findings)
        ok = errors == 0 and not (strict and warnings)
        return {
            "ok": ok,
            "strict": strict,
            "summary": {
                "skills": len(self.skills),
                "symlinks": len(self.links),
                "errors": errors,
                "warnings": warnings,
            },
            "skills": self.skills,
            "findings": [asdict(f) for f in findings],
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="workspace to check (default: this repository)")
    parser.add_argument("--json", action="store_true", help="print a machine-readable JSON report")
    parser.add_argument("--strict", action="store_true", help="treat warnings as failures")
    args = parser.parse_args(argv)

    if not args.root.is_dir():
        message = "workspace root is not a directory"
        if args.json:
            print(json.dumps({"ok": False, "error": message}, indent=2))
        else:
            print(f"error: {message}", file=sys.stderr)
        return 2

    report = Inventory(args.root).run(strict=args.strict)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for finding in report["findings"]:
            location = finding["path"]
            if finding["line"]:
                location += f":{finding['line']}"
            print(f"{finding['severity'].upper()} [{finding['code']}] {location}: {finding['message']}")
        summary = report["summary"]
        status = "OK" if report["ok"] else "DRIFT"
        print(
            f"{status}: {summary['skills']} skills, {summary['symlinks']} symlinks, "
            f"{summary['errors']} errors, {summary['warnings']} warnings"
        )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
