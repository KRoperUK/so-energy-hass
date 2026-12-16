# Agent notes (so-energy-hass)

- Thin HA integration over the `so-energy` PyPI library. API, auth and parsing
  changes belong in `so-energy-py`, not here.
- **Never retry a rejected login.** On `AuthError`, raise `ConfigEntryAuthFailed`
  and persist a flag in the entry so HA restarts don't spend more attempts; only a
  successful reauth clears it.
- An expired token (`NotLoggedInError`) gets exactly one fresh login per poll.
- The library pin is exact and lives in two places: `manifest.json` `requirements`
  and `requirements_test.txt` (currently `so-energy==0.3.0`). Bump both together
  (CI checks).
- The recorder tests need Python 3.14.10+; 3.14.2 fails on HA's lazy annotations.
  Usage is imported every 6 hours (`USAGE_INTERVAL`) with a 7-day HH rewrite
  window and 59-day first back-fill; a usage failure warns and retries without
  failing the poll.
- `translations/en.json` is a copy of `strings.json`; edit `strings.json` and copy
  it over (pre-commit and CI check).
- Diagnostics are allowlist-built. Never put credentials, tokens, account number,
  MPAN/MPRN, meter serials or the address in diagnostics, attributes, device names
  or entity names.
- Tests mock the client class; no test may reach the real API.
- Conventional commits drive release-please; don't hand-edit versions.
