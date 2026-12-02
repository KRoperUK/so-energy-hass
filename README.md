# So Energy for Home Assistant

Unofficial Home Assistant integration for **So Energy**, the UK electricity and gas
supplier. It reads your tariff's unit rates and standing charges, your account
balance and your next Direct Debit through the same API as the So Energy app and
online account, using the [`so-energy`](https://github.com/KRoperUK/so-energy-py)
library.

> Not affiliated with or endorsed by So Energy. It uses a private API that can
> change without notice. The So Energy name and logo are trademarks of So Energy
> and are used only to identify the service.

**Status: early.** Tariffs, balance and the Direct Debit work. Half-hourly usage
for the Energy dashboard is planned: see [Known limitations](#known-limitations).

## Use cases

- Price your electricity and gas on the **Energy dashboard** with your real So
  Energy tariff.
- Get a reminder before a Direct Debit is taken, or when your balance changes.
- Keep an eye on your tariff, and when it ends, without opening the app.

## Supported accounts

There's no hardware: the integration connects to your So Energy online account
(the email and password you use for the app or website). One device is created
per account.

| Account | Status |
| --- | --- |
| Credit account with single-rate electricity and/or gas | Supported |
| Economy 7 or other multi-rate electricity | Partly: the unit rate sensor stays unavailable (see below); everything else works |
| Smart Pay As You Go | Not tested |
| A login with several accounts | Only the account the So Energy app opens on is added |

## What you get

One device per account:

| Sensor | Example | Notes |
| --- | --- | --- |
| Account balance | `£12.34` | **Positive means in credit**, negative means you owe So Energy. |
| Next payment | `£100.00` | Next Direct Debit amount. |
| Next payment date | `2026-02-01` | |
| Electricity unit rate | `£0.25/kWh` | Including VAT. Use it as the electricity price in the Energy dashboard. Attributes: `tariff`, `active`, `start_date`, `end_date`, `vat_rate`, `rates`. |
| Electricity standing charge | `£0.50/day` | Including VAT. |
| Gas unit rate | `£0.06/kWh` | Including VAT. Same attributes as electricity. |
| Gas standing charge | `£0.30/day` | Including VAT. |

The fuel sensors exist only for the fuels your account has a tariff for. Before
your supply starts, they show the tariff you're switching to, with the `active`
attribute `false`. Once a tariff has ended and no new one is due, they go
unavailable.

The integration is read-only: it has no actions, and it can't submit meter
readings, change your Direct Debit or make payments.

## How data is updated

The integration polls So Energy every **hour**. Each poll reads the account,
its tariff agreements and the Direct Debit schedule.

Login happens once, at setup. So Energy's access token lasts about an hour; the
integration renews it with the session So Energy issued at login (which lasts
months), so it doesn't send your password again. Only if that session is
rejected does it log in again, once. It never retries a rejected login.

To refresh sooner, run the `homeassistant.update_entity` action on any of the
integration's sensors. If So Energy can't be reached, the sensors go
unavailable, Home Assistant logs the outage once, and they come back on the next
successful poll.

## Installation

### HACS (recommended)

1. In HACS, open the menu → **Custom repositories**, add
   `https://github.com/KRoperUK/so-energy-hass` as an **Integration**.
2. Install **So Energy** and restart Home Assistant.

### Manual

Copy `custom_components/so_energy` into your Home Assistant
`config/custom_components/` folder and restart.

Requires Home Assistant 2026.8 or newer.

## Setup

**Settings → Devices & services → Add integration → So Energy**, then enter the
**email** and **password** of your So Energy online account.

The integration checks them by logging in once before it creates the entry. It
has no options to configure afterwards.

> ⚠️ So Energy locks the account for about 5 minutes after several failed logins.
> The integration never retries a rejected login: it stops polling and asks you
> to reauthenticate, and it won't try the old password again after a restart.

## Changing the password

- **Before it fails:** Settings → Devices & services → So Energy → ⋮ →
  **Reconfigure**, then enter your email and new password.
- **After it fails:** if you change your password, the next poll that needs a
  login fails and Home Assistant shows a **Reauthenticate** prompt.

Both must log in to the same So Energy account. To use a different account, add
the integration again rather than reconfiguring.

## Automation examples

Remind yourself the day before a Direct Debit is taken:

```yaml
alias: So Energy payment reminder
triggers:
  - trigger: time
    at: "09:00:00"
conditions:
  - condition: template
    value_template: >
      {{ states('sensor.so_energy_next_payment_date')
         == ((now() + timedelta(days=1)).date() | string) }}
actions:
  - action: notify.notify
    data:
      message: >
        So Energy will take
        £{{ states('sensor.so_energy_next_payment') }} tomorrow.
mode: single
```

Get told when your account goes into debit:

```yaml
alias: So Energy account in debit
triggers:
  - trigger: numeric_state
    entity_id: sensor.so_energy_account_balance
    below: 0
actions:
  - action: notify.notify
    data:
      message: >
        Your So Energy account is £{{ (trigger.to_state.state | float(0) | abs) | round(2) }} in debit.
mode: single
```

### Energy dashboard

Settings → Dashboards → Energy → **Electricity grid** → your grid consumption
→ **Use an entity with current price** → `sensor.so_energy_electricity_unit_rate`.
For gas, the same with `sensor.so_energy_gas_unit_rate`. The standing charges
aren't part of the Energy dashboard's cost.

Until the usage import lands, the consumption itself has to come from elsewhere,
for example a smart meter reader (CAD/IHD) or the meter's own integration.

## Known limitations

- **No usage yet.** Half-hourly consumption from your smart meter is planned as
  imported statistics; it needs live data to confirm the format first.
- **Multi-rate tariffs.** For Economy 7 and other multi-rate tariffs, the unit
  rate sensor stays unavailable, because which hours each rate covers isn't
  confirmed yet. The rates are still listed in the `rates` attribute.
- **One account per entry.** A login with several accounts adds only the one the
  So Energy app opens on.
- **Lockout.** Several failed logins lock the account for about 5 minutes,
  including in the app. The integration never retries a login, but a wrong
  password entered during setup, reauthentication or reconfiguration still counts.
- **Unofficial API.** So Energy can change it at any time, which may break the
  integration until it's updated.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| "So Energy rejected the email or password" or a **Reauthenticate** prompt | Check them by logging in at so.energy first, as each failed login counts toward the lockout. |
| "So Energy has locked this account" | Wait about 5 minutes, then try once with the correct password. |
| "This login doesn't reach the So Energy account set up here" | The login belongs to a different So Energy account. Add the integration again for it instead. |
| Sensors are unavailable | So Energy couldn't be reached. They come back on the next successful poll; check the logs for the error. |
| A unit rate is unavailable but the standing charge works | Your tariff has more than one unit rate (see Known limitations). |

If that doesn't help, enable debug logging for `custom_components.so_energy` and
`so_energy`, and include the integration's diagnostics download (it contains no
credentials, account number, MPAN/MPRN or prices) when
[opening an issue](https://github.com/KRoperUK/so-energy-hass/issues). Don't
attach unredacted logs.

## Removal

1. **Settings → Devices & services → So Energy → ⋮ → Delete**.
2. If installed through HACS, remove it from HACS too and restart.

Deleting the entry removes the stored email and password from Home Assistant.
It doesn't change anything on your So Energy account.

## License

MIT
