# Codex Skills Repository Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and publish a scalable repository containing the reviewed Veles skill, repository validation, secret scanning, tests, documentation, and CI.

**Architecture:** Store each standalone skill under `skills/<skill-name>` and keep all skill-owned resources inside that directory. A repository-level Python validator checks skill metadata, local links, generated artifacts, common secret signatures, personal paths, and high-entropy token candidates; GitHub Actions runs the validator and the first skill’s tests.

**Tech Stack:** Python 3.11+, `unittest`, PyYAML, GitHub Actions, Git.

**Spec:** `docs/superpowers/specs/2026-08-23-codex-skills-repository-design.md`

## Global Constraints

- Branch is `main` in a dedicated clone of `git@github.com:2heoh/codex-skills.git`.
- Do not add `.codex-plugin`; this repository stores standalone skill sources.
- Do not change the trading-analysis behavior of `calculate-veles-intraday-settings`.
- Do not commit credentials, personal paths, caches, `.pyc`, virtual environments, or test caches.
- Keep `POLUSDT` only in deterministic tests/fixtures; remove it from the user-facing default prompt.
- Secret findings must show rule and path without printing a complete suspected secret.

---

### Task 1: Repository validator tests

**Files:**
- Create: `scripts/tests/test_validate_skills.py`
- Test: `scripts/tests/test_validate_skills.py`

**Interfaces:**
- Consumes: future module `scripts/validate_skills.py` loaded by path.
- Produces: executable expectations for `validate_repository(root: Path) -> list[Finding]`, where `Finding` exposes `rule`, `path`, and redacted `message` strings.

- [ ] **Step 1: Write failing tests for a valid skill and structural failures**

Create temporary repositories and helper methods that write files under `skills/<name>`. Cover a valid `SKILL.md`, directory/frontmatter name mismatch, duplicate names, a missing linked reference, and tracked `__pycache__/module.pyc`.

```python
def test_valid_skill_has_no_findings(self):
    self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
    self.assertEqual(validate_repository(self.root), [])

def test_name_must_match_directory(self):
    self.write_skill("demo-skill", "other-name", "Use when testing demos.")
    self.assertIn("skill_name_mismatch", self.rules())

def test_missing_markdown_reference_is_reported(self):
    self.write_skill(
        "demo-skill",
        "demo-skill",
        "Use when testing demos.",
        body="Read [guide](references/guide.md).",
    )
    self.assertIn("missing_local_reference", self.rules())
```

- [ ] **Step 2: Write failing tests for secret and personal-data scanning**

Cover a private-key header, a GitHub token prefix, a credential assignment, a personal absolute path, and a high-entropy quoted token. Construct fake signatures from fragments so the repository never stores a complete secret-looking test value. Assert that findings contain the rule and path but not the complete generated value.

```python
def test_secret_value_is_redacted(self):
    self.write_skill("demo-skill", "demo-skill", "Use when testing demos.")
    secret = "github" + "_pat_" + "0123456789abcd" + "efghijklmnop"
    self.write("skills/demo-skill/example.txt", f"token={secret}\n")
    findings = validate_repository(self.root)
    self.assertIn("secret_signature", {item.rule for item in findings})
    self.assertNotIn(secret, "\n".join(item.message for item in findings))
```

- [ ] **Step 3: Run tests and verify RED**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_*.py'`

Expected: FAIL because `scripts/validate_skills.py` and its public interface do not exist.

---

### Task 2: Minimal validator implementation

**Files:**
- Create: `scripts/validate_skills.py`
- Modify: `scripts/tests/test_validate_skills.py`
- Create: `requirements-dev.txt`

**Interfaces:**
- Produces: `Finding(rule: str, path: str, message: str)` dataclass.
- Produces: `validate_repository(root: Path) -> list[Finding]`.
- Produces: CLI `python3 scripts/validate_skills.py [repo-root]`, exit `0` with `Validated N skill(s)` or exit `1` with redacted findings.

- [ ] **Step 1: Add PyYAML dependency**

```text
PyYAML>=6.0,<7
```

- [ ] **Step 2: Implement frontmatter and repository discovery**

Implement `_read_frontmatter`, scan direct children of `skills/`, require a mapping with non-empty string `name` and `description`, and compare name to directory. Track duplicate names even when directories differ.

```python
@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    message: str

def validate_repository(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    skills_root = root / "skills"
    # discover directories, validate SKILL.md, links, artifacts, and text files
    return sorted(findings, key=lambda item: (item.path, item.rule, item.message))
```

- [ ] **Step 3: Implement local-link and artifact checks**

Parse Markdown targets from `SKILL.md`, ignore anchors and targets containing a URI scheme, strip optional fragments, and require remaining paths to resolve inside the skill directory. Flag `__pycache__`, `.pyc`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, and virtual-environment directory names.

- [ ] **Step 4: Implement redacted secret scanning**

Scan UTF-8 text only. Detect private-key headers, common provider token prefixes, credential assignments, personal absolute paths, and quoted high-entropy strings of at least 24 characters. Report only the line number and detector label.

```python
def _finding(rule: str, path: Path, line: int, label: str) -> Finding:
    return Finding(rule, path.as_posix(), f"line {line}: {label} (value redacted)")
```

Do not treat public HTTP URLs, the `BTCUSDT` reference symbol, ordinary test tickers, numeric fixture data, or documented numeric thresholds as secrets.

- [ ] **Step 5: Run validator tests and verify GREEN**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_*.py'`

Expected: all repository-validator tests pass.

- [ ] **Step 6: Run validator CLI against the repository skeleton**

Run: `python3 scripts/validate_skills.py .`

Expected before importing skills: exit `0`, `Validated 0 skill(s)`.

---

### Task 3: Import and sanitize the Veles skill

**Files:**
- Create: `skills/calculate-veles-intraday-settings/**`
- Modify: `skills/calculate-veles-intraday-settings/agents/openai.yaml`

**Interfaces:**
- Consumes: personal source directory `~/.codex/skills/calculate-veles-intraday-settings`.
- Produces: independently installable skill directory with unchanged calculation code and tests.

- [ ] **Step 1: Copy the skill without generated artifacts**

Use a mechanical directory copy excluding `__pycache__`, `*.pyc`, `.pytest_cache`, `.mypy_cache`, and `.ruff_cache`. Verify the destination contains `SKILL.md`, `agents/openai.yaml`, references, scripts, tests, and fixtures.

- [ ] **Step 2: Generalize the default prompt**

Replace only the symbol-specific prompt with:

```yaml
default_prompt: "Use $calculate-veles-intraday-settings to calculate or review manual Veles bot settings for the cryptocurrency symbol I provide."
```

- [ ] **Step 3: Run repository validation**

Run: `python3 scripts/validate_skills.py .`

Expected: `Validated 1 skill(s)` with zero findings.

- [ ] **Step 4: Run all existing Veles tests**

Run from `skills/calculate-veles-intraday-settings/scripts`:

`python3 -m unittest discover -s tests -p 'test_*.py'`

Expected: 74 tests pass.

---

### Task 4: Repository documentation and CI

**Files:**
- Create: `.gitignore`
- Create: `README.md`
- Create: `.github/workflows/validate.yml`

**Interfaces:**
- Consumes: validator CLI and the Veles test layout.
- Produces: contributor workflow and push/PR quality gate.

- [ ] **Step 1: Add repository ignore rules**

Ignore macOS metadata, Python caches, coverage/test caches, virtual environments, build outputs, and editor-local files. Do not ignore `skills/`, fixtures, references, or workflow files.

- [ ] **Step 2: Document adding and validating skills**

README sections: purpose, layout, adding a skill, local validation commands, installing/copying one skill, security rules, and the distinction between standalone skill sources and future plugin packaging. Link the official OpenAI Build skills documentation.

- [ ] **Step 3: Add GitHub Actions validation**

Pin the current `actions/checkout` v7 and `actions/setup-python` v7 commits with Python `3.12`. Install `requirements-dev.txt`, run repository-validator tests, validate the tree, and run the Veles tests from their `scripts` working directory.

- [ ] **Step 4: Run local CI-equivalent commands**

```bash
python3 -m unittest discover -s scripts/tests -p 'test_*.py'
python3 scripts/validate_skills.py .
cd skills/calculate-veles-intraday-settings/scripts
python3 -m unittest discover -s tests -p 'test_*.py'
```

Expected: all commands exit `0` and both test suites report zero failures.

---

### Task 5: Staged-content audit, commit, and push

**Files:**
- Modify: Git index and repository history only.

**Interfaces:**
- Consumes: complete validated repository tree.
- Produces: committed and pushed `origin/main`.

- [ ] **Step 1: Review untracked and modified files**

Run `git status --short`, `git diff --check`, and inspect all files listed by `git status`. Confirm no caches or unrelated files are present.

- [ ] **Step 2: Stage intended files and audit exact staged content**

Run `git add` with explicit repository paths. Then run:

```bash
git diff --cached --check
git diff --cached --stat
python3 scripts/validate_skills.py .
```

Inspect `git diff --cached` and run the signature/entropy scanner against staged blobs or an equivalent clean export of the index. Expected: zero secret, login, personal-path, or generated-artifact findings.

- [ ] **Step 3: Commit**

Run:

```bash
git commit -m "feat: add scalable Codex skills repository"
```

- [ ] **Step 4: Verify the commit and clean tree**

Run `git status --short`, `git show --stat --oneline HEAD`, and re-run the full local CI-equivalent commands from the committed tree.

- [ ] **Step 5: Push and verify upstream**

Run `git push -u origin main`. Then verify with `git status -sb` and `git ls-remote --heads origin main` that local `HEAD` equals `refs/heads/main`.
