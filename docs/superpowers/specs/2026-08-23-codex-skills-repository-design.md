# Codex Skills Repository Design

## Goal

Create a scalable source repository for standalone Codex skills and publish the existing `calculate-veles-intraday-settings` skill as its first entry. The repository must make future skills easy to add, validate, test, and inspect for accidental credentials or personal data.

## Non-goals

- Do not package the repository as a Codex plugin yet.
- Do not add a marketplace manifest or `.codex-plugin` directory.
- Do not change the trading-analysis behavior of the Veles skill while moving it.
- Do not commit generated caches, virtual environments, local paths, credentials, or authentication material.

## Repository layout

```text
codex-skills/
├── .github/workflows/validate.yml
├── .gitignore
├── README.md
├── requirements-dev.txt
├── scripts/
│   ├── validate_skills.py
│   └── tests/test_validate_skills.py
└── skills/
    └── calculate-veles-intraday-settings/
        ├── SKILL.md
        ├── agents/openai.yaml
        ├── references/
        └── scripts/
```

Every child of `skills/` is a self-contained skill. Its directory name must equal the `name` in `SKILL.md`. Optional `agents`, `assets`, `references`, and `scripts` stay inside that skill so it can be copied or installed independently.

## First skill import

Copy the current personal `~/.codex/skills/calculate-veles-intraday-settings` directory without `__pycache__`, `.pyc`, test caches, or other generated files. Preserve its source, tests, fixtures, references, and `agents/openai.yaml`.

Replace the symbol-specific `POLUSDT` default prompt in `agents/openai.yaml` with a generic prompt that asks for the symbol supplied by the user. Keep `POLUSDT` inside the deterministic tests and fixture because it is test data, not configuration or personal information.

Intentional constants remain unchanged:

- the public Binance Futures base URL;
- `BTCUSDT` as the correlation reference;
- documented thresholds for liquidity, correlation, ATR, lifecycle, and risk gates.

## Repository validation

`scripts/validate_skills.py` will scan every `skills/*` directory and fail when:

- `SKILL.md` is missing or its YAML frontmatter is invalid;
- required `name` or `description` fields are missing;
- the frontmatter name differs from the directory name;
- duplicate skill names exist;
- a linked local reference from `SKILL.md` is missing;
- generated Python artifacts are tracked;
- files contain common secret signatures, private-key headers, credential assignments, personal absolute paths, or high-entropy token candidates.

The scanner reports the file and rule but never prints a complete suspected secret. Known public URLs, test symbols, and numeric market fixtures are not findings.

The validator uses PyYAML from `requirements-dev.txt`. Its own unit tests cover valid skills, malformed frontmatter, name mismatches, missing references, forbidden artifacts, and redacted secret findings.

## Continuous integration

`.github/workflows/validate.yml` runs on pushes and pull requests. It will:

1. install the development requirements;
2. run the repository-validator tests;
3. validate all skills and scan them for secrets/hardcoded personal data;
4. run the Veles skill’s existing Python test suite from its `scripts` directory.

The initial workflow is repository-specific where needed. Future skills can add their own test command without changing another skill’s internal structure.

## Documentation

The root `README.md` explains the layout, how to add a skill, how to validate locally, and how to install or copy an individual skill. It states that the repository stores standalone skill sources; plugin packaging can be added later as a separate distribution layer.

## Git and publication

- Use branch `main`.
- Review the staged file list and staged diff before commit.
- Run the validator, all tests, and a final secret scan against the exact staged content.
- Commit the repository structure and first skill.
- Push `main` to `git@github.com:2heoh/codex-skills.git` and set upstream tracking.

## Acceptance criteria

- The expected tree exists and contains no generated caches.
- The generic default prompt contains no fixed trading symbol.
- Repository validator tests pass.
- The repository validator passes against the complete tree.
- All existing Veles tests pass.
- The staged-content secret scan reports zero findings.
- `main` is pushed successfully and the local branch tracks `origin/main`.
