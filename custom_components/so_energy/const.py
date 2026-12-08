"""Constants for the So Energy integration."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "so_energy"
NAME = "So Energy"
MANUFACTURER = "So Energy"
VERSION = "0.1.0"  # x-release-please-version

PLATFORMS: list[Platform] = [Platform.SENSOR]

CONF_ACCOUNT_ID = "account_id"
# Set when So Energy rejected the login. While present, setup refuses to log in
# again: repeated failed logins lock the account, and every Home Assistant
# restart would otherwise spend one. Cleared by a successful reauth.
CONF_AUTH_FAILED = "auth_failed"

# Tariffs, balance and the Direct Debit change rarely.
SCAN_INTERVAL = timedelta(hours=1)
# Usage settles a day or more late; each import is about 9 requests.
USAGE_INTERVAL = timedelta(hours=6)

# The agreement fuel types the API returns, in the order sensors are created.
FUELS: dict[str, str] = {"Electricity": "electricity", "Gas": "gas"}
