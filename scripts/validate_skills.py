#!/usr/bin/env python3
"""Validate standalone skills and reject common credential leaks."""

from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import yaml


GENERATED_PARTS = {
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    "venv",
}
SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bASIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(
        r"(?i)\b(?:api[_-]?key|client[_-]?secret|password|passwd|token)\b"
        r"\s*[:=]\s*[\"']?[^\s\"']{8,}"
    ),
)
PERSONAL_PATH_PATTERNS = (
    re.compile(r"/(?:Users|home)/[^/\s]+/"),
    re.compile(r"[A-Za-z]:\\Users\\[^\\\s]+\\"),
)
PERSONAL_IDENTIFIER = re.compile(
    r"(?i)\b(?:login|username|user_name|email)\b"
    r"\s*[:=]\s*[\"'][^\"']+[\"']"
)
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
QUOTED_TOKEN = re.compile(r"[\"']([A-Za-z0-9_./+=-]{24,})[\"']")


@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    message: str


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _finding(
    rule: str,
    path: Path,
    root: Path,
    line: int | None,
    label: str,
) -> Finding:
    location = f"line {line}: " if line is not None else ""
    return Finding(
        rule=rule,
        path=_relative(path, root),
        message=f"{location}{label} (value redacted)",
    )


def _read_frontmatter(path: Path) -> tuple[dict[str, object] | None, str | None]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"cannot read SKILL.md: {exc.__class__.__name__}"
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, "SKILL.md must start with YAML frontmatter"
    try:
        end = next(index for index, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration:
        return None, "SKILL.md frontmatter is not closed"
    try:
        data = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError:
        return None, "SKILL.md frontmatter is invalid YAML"
    if not isinstance(data, dict):
        return None, "SKILL.md frontmatter must be a mapping"
    name = data.get("name")
    description = data.get("description")
    if not isinstance(name, str) or not name.strip():
        return None, "frontmatter requires a non-empty name"
    if not isinstance(description, str) or not description.strip():
        return None, "frontmatter requires a non-empty description"
    return data, None


def _link_target(raw_target: str) -> str | None:
    target = raw_target.strip().strip("<>")
    if not target or target.startswith("#"):
        return None
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
        return None
    if " " in target:
        target = target.split(" ", 1)[0]
    return unquote(target.split("#", 1)[0]) or None


def _validate_links(skill_dir: Path, skill_file: Path, root: Path) -> list[Finding]:
    findings: list[Finding] = []
    text = skill_file.read_text(encoding="utf-8")
    resolved_skill_dir = skill_dir.resolve()
    for match in MARKDOWN_LINK.finditer(text):
        target = _link_target(match.group(1))
        if target is None:
            continue
        destination = (skill_dir / target).resolve()
        try:
            destination.relative_to(resolved_skill_dir)
            is_inside = True
        except ValueError:
            is_inside = False
        if not is_inside or not destination.exists():
            line = text.count("\n", 0, match.start()) + 1
            findings.append(
                _finding(
                    "missing_local_reference",
                    skill_file,
                    root,
                    line,
                    "local Markdown reference is missing or escapes the skill",
                )
            )
    return findings


def _entropy(value: str) -> float:
    frequencies = (value.count(char) / len(value) for char in set(value))
    return -sum(probability * math.log2(probability) for probability in frequencies)


def _scan_text_file(path: Path, root: Path) -> list[Finding]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    findings: list[Finding] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if any(pattern.search(line) for pattern in SECRET_PATTERNS):
            findings.append(
                _finding(
                    "secret_signature",
                    path,
                    root,
                    line_number,
                    "possible credential or private key",
                )
            )
        if any(pattern.search(line) for pattern in PERSONAL_PATH_PATTERNS):
            findings.append(
                _finding(
                    "personal_path",
                    path,
                    root,
                    line_number,
                    "personal absolute path",
                )
            )
        if PERSONAL_IDENTIFIER.search(line):
            findings.append(
                _finding(
                    "personal_identifier",
                    path,
                    root,
                    line_number,
                    "hardcoded login or email identifier",
                )
            )
        for match in QUOTED_TOKEN.finditer(line):
            candidate = match.group(1)
            if candidate.startswith(("http://", "https://")):
                continue
            if _entropy(candidate) >= 4.2:
                findings.append(
                    _finding(
                        "high_entropy_token",
                        path,
                        root,
                        line_number,
                        "high-entropy quoted token",
                    )
                )
                break
    return findings


def _git_tracked_files(root: Path) -> set[str] | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            check=False,
            capture_output=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return {
        entry.decode("utf-8", errors="surrogateescape")
        for entry in result.stdout.split(b"\0")
        if entry
    }


def validate_repository(root: Path) -> list[Finding]:
    root = root.resolve()
    skills_root = root / "skills"
    if not skills_root.exists():
        return []
    findings: list[Finding] = []
    tracked_files = _git_tracked_files(root)
    names: dict[str, list[Path]] = {}
    for skill_dir in sorted(path for path in skills_root.iterdir() if path.is_dir()):
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.is_file():
            findings.append(
                Finding(
                    "missing_skill_file",
                    _relative(skill_dir, root),
                    "SKILL.md is required",
                )
            )
        else:
            metadata, error = _read_frontmatter(skill_file)
            if error is not None:
                findings.append(
                    Finding(
                        "invalid_frontmatter",
                        _relative(skill_file, root),
                        error,
                    )
                )
            elif metadata is not None:
                name = str(metadata["name"])
                names.setdefault(name, []).append(skill_file)
                if name != skill_dir.name:
                    findings.append(
                        Finding(
                            "skill_name_mismatch",
                            _relative(skill_file, root),
                            "frontmatter name must match the skill directory",
                        )
                    )
                findings.extend(_validate_links(skill_dir, skill_file, root))
        for path in sorted(skill_dir.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix == ".pyc" or any(part in GENERATED_PARTS for part in path.parts):
                relative_path = _relative(path, root)
                if tracked_files is None or relative_path in tracked_files:
                    findings.append(
                        Finding(
                            "generated_artifact",
                            relative_path,
                            "generated files must not be committed",
                        )
                    )
                continue
            findings.extend(_scan_text_file(path, root))
    for name, files in names.items():
        if len(files) > 1:
            for path in files:
                findings.append(
                    Finding(
                        "duplicate_skill_name",
                        _relative(path, root),
                        f"skill name {name!r} is duplicated",
                    )
                )
    return sorted(findings, key=lambda item: (item.path, item.rule, item.message))


def _skill_count(root: Path) -> int:
    skills_root = root / "skills"
    if not skills_root.exists():
        return 0
    return sum(path.is_dir() for path in skills_root.iterdir())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    findings = validate_repository(args.root)
    if findings:
        for item in findings:
            print(f"{item.path}: {item.rule}: {item.message}", file=sys.stderr)
        print(f"Validation failed with {len(findings)} finding(s).", file=sys.stderr)
        return 1
    print(f"Validated {_skill_count(args.root)} skill(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
