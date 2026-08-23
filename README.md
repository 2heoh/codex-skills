# Codex Skills

Source repository for reusable standalone Codex skills. Each skill is self-contained under `skills/<skill-name>` and can include instructions, references, scripts, tests, assets, and optional UI metadata.

OpenAI’s skill format is documented in [Build skills](https://learn.chatgpt.com/docs/build-skills).

## Repository layout

```text
skills/
└── skill-name/
    ├── SKILL.md
    ├── agents/openai.yaml   # optional
    ├── references/         # optional
    ├── scripts/            # optional
    └── assets/             # optional
```

`SKILL.md` must contain YAML frontmatter with `name` and `description`. The frontmatter name must match the directory name.

## Available skills

- [`calculate-veles-intraday-settings`](skills/calculate-veles-intraday-settings) — calculate or review intraday Veles bot settings, grids, filters, take profits, stop losses, and backtest iterations.
- [`search-coin-in-play`](skills/search-coin-in-play) — scan Binance USDT perpetual futures for active 1–3 day moves and separately rank their suitability for long setups.

## Add a skill

1. Create `skills/<skill-name>/SKILL.md`.
2. Keep skill-owned references, scripts, tests, fixtures, and assets inside that directory.
3. Do not add credentials, account identifiers, personal absolute paths, caches, or generated files.
4. Install the development dependency and run the repository checks:

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m unittest discover -s scripts/tests -p 'test_*.py'
python3 scripts/validate_skills.py .
```

Run a skill’s own tests from the working directory expected by that skill. For the Veles skill:

```bash
cd skills/calculate-veles-intraday-settings/scripts
python3 -m unittest discover -s tests -p 'test_*.py'
```

For the coin-in-play scanner:

```bash
cd skills/search-coin-in-play
PYTHONPATH=scripts python3 -m unittest discover -s tests -p 'test_*.py'
```

## Install locally

Codex discovers personal skills under `$HOME/.agents/skills`. After cloning this repository, copy or symlink one complete skill directory there:

```bash
mkdir -p "$HOME/.agents/skills"
ln -s "$PWD/skills/calculate-veles-intraday-settings" \
  "$HOME/.agents/skills/calculate-veles-intraday-settings"
```

Codex supports symlinked skill directories. Restart Codex only if a new or updated skill is not detected automatically.

## Security checks

`scripts/validate_skills.py` rejects common secret signatures, private-key headers, credential assignments, personal absolute paths, high-entropy token candidates, and generated artifacts. Suspected values are redacted in validator output.

The scanner is a guardrail, not a substitute for reviewing `git diff --cached` before every push.

## Distribution

This repository stores standalone skill sources. If these skills need installable distribution across ChatGPT and Codex, package them as a plugin in a separate distribution layer rather than mixing plugin manifests into individual skill directories.
