"""release-please bumps the version in three files; this catches them drifting apart."""

import json
from pathlib import Path

import custom_components.so_energy  # noqa: F401  (counts the package towards coverage)
from custom_components.so_energy.const import DOMAIN, VERSION

MANIFEST = json.loads((Path(__file__).parents[1] / "custom_components" / DOMAIN / "manifest.json").read_text())


def test_manifest_matches_const() -> None:
    assert MANIFEST["domain"] == DOMAIN
    assert MANIFEST["version"] == VERSION
