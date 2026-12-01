# Contributing

## Setup

```bash
uv venv --python 3.14
uv pip install -r requirements_test.txt
pre-commit install
```

## Checks (the gate)

```bash
pre-commit run --all-files
mypy
pytest --cov=custom_components.so_energy --cov-report=term-missing
```

CI also runs the tests against the oldest supported Home Assistant (`hacs.json`),
HACS validation, hassfest, and builds the HACS zip.

## Conventions

- Conventional commit PR titles (`feat:`, `fix:`, `docs:`); they drive release-please.
- No real account data in code, tests, fixtures or PRs.
- Edit `strings.json`, then copy it to `translations/en.json`.
