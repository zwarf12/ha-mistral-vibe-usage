# Mistral Vibe Usage

Mistral Vibe Usage is a Home Assistant custom integration that polls Mistral's
billing APIs and exposes Vibe Code and API allowance sensors. Optional
Enterprise Admin API sensors provide rate-limit and daily Vibe token analytics.

## Installation

### HACS

1. In Home Assistant, open **HACS** and add a custom repository:
   `https://github.com/zwarf12/ha-mistral-vibe-usage` (category: **Integration**).
2. Find **Mistral Vibe Usage** in HACS and select **Download**.
3. Restart Home Assistant.

### Manual

Copy the `custom_components/mistral_vibe_usage` directory into the
`custom_components` directory in your Home Assistant configuration directory,
then restart Home Assistant.

## Configuration

Open **Settings → Devices & services → Add integration** and select **Mistral
Vibe Usage**.

- **Primary API key:** create or copy a key from
  [console.mistral.ai](https://console.mistral.ai/). This key is required.
- **Enterprise admin API key:** optional; required only for the Enterprise
  Admin API sensors.
- **Scan interval:** optional polling interval in seconds. The default is
  **900 seconds**, and the allowed range is **300–86400 seconds**.

### Admin key rotation in v0.1.0

An admin-key failure affects only the optional Admin sensors; primary plan and
budget sensors continue to refresh. v0.1.0 does not provide an in-app flow for
replacing the admin key. If that key is rotated or revoked, remove and re-add
**Mistral Vibe Usage**, then enter the primary key and replacement admin key.
Have both the primary and replacement admin keys available before removing the
existing entry. Full admin-key reconfigure is planned for a later release.

Admin failure logs use a fixed category (`auth`, `permission`, `connection`,
`rate_limit`, `response`, or `other`); these category messages contain no key
material.

## Sensors

The sensor keys below are the stable identifiers used by the integration.
Entity availability depends on the selected plan, returned budget data, and
API permissions.

### Vibe Code budget

| Sensor key | Description |
| --- | --- |
| `vibe_usage_percentage` | Percentage of the Vibe allowance used. |
| `vibe_budget_used` | Monetary amount used. |
| `vibe_budget_remaining` | Allowance remaining; negative values represent overage. |
| `vibe_budget_limit` | Monetary allowance limit. |
| `vibe_reset_at` | Next allowance reset timestamp. |
| `vibe_days_until_reset` | Days remaining until the reset. |
| `vibe_pace_per_day` | Average monetary usage per elapsed day. |
| `vibe_projected_percentage` | Projected usage percentage at period end. |
| `vibe_week_usage_percentage` | Usage percentage for the weekly window. |
| `vibe_5h_usage_percentage` | Usage percentage for the five-hour window. |

### API budget

| Sensor key | Description |
| --- | --- |
| `api_usage_percentage` | Percentage of the API allowance used. |
| `api_budget_used` | Monetary amount used. |
| `api_budget_remaining` | Allowance remaining; negative values represent overage. |
| `api_budget_limit` | Monetary allowance limit. |
| `api_reset_at` | Next allowance reset timestamp. |
| `api_days_until_reset` | Days remaining until the reset. |
| `api_pace_per_day` | Average monetary usage per elapsed day. |
| `api_projected_percentage` | Projected usage percentage at period end. |

Weekly and five-hour usage-percentage sensors are Vibe-only.

### Plan and organization

| Sensor key | Description |
| --- | --- |
| `plan_name` | Current Mistral plan name. |
| `organization_name` | Current organization name, when available. |

### Binary sensors

| Sensor key | Description |
| --- | --- |
| `vibe_payg` | Whether pay-as-you-go is enabled for the Vibe budget. |
| `api_payg` | Whether pay-as-you-go is enabled for the API budget. |
| `vibe_over_pace` | Whether Vibe usage is ahead of the projected pace. |

### Enterprise Admin API

These sensors are available only when an Enterprise admin API key is
configured and the corresponding Admin API data is accessible.

| Sensor key | Description |
| --- | --- |
| `admin_requests_per_second` | Admin API requests-per-second rate limit. |
| `admin_vibe_tokens_input` | Latest daily Vibe input-token count. |
| `admin_vibe_tokens_output` | Latest daily Vibe output-token count. |
| `admin_vibe_tokens_cached` | Latest daily Vibe cached-token count. |
| `admin_vibe_sessions` | Latest daily Vibe session count. |

## Budgets and overage

Budget values are **monetary amounts, not token counts**. Monetary sensors use
the ISO 4217 currency returned by Mistral. Usage percentages can exceed 100
when pay-as-you-go overage is present and are **never clamped** to 100.

A missing budget, a non-positive initial budget, or a null currency means
there is no usable allowance; it does **not** mean 0% usage. Remaining budget
is limit minus used and is not clamped, so a negative value represents overage.
This availability rule also applies to the week and 5h inner-window percentage sensors.

## Pace and projection

The integration derives each window's start from its name and reset timestamp:

- `month` and `seat_month`: reset minus one calendar month;
- `week`: reset minus seven days;
- `5h`: reset minus five hours;
- unknown window names: no pace or projection.

For a known window, elapsed fraction is:

```text
elapsed = (now - start) / (reset - start)
```

Projected period-end percentage is `usage_percentage / elapsed`, but only when
`elapsed >= 0.02`; otherwise projection is unavailable. Negative elapsed values
are treated as zero. The integration never substitutes a guessed 30-day period.
Pace, projection, and over-pace state require a unique `month`/`seat_month`
window whose reset matches the budget's top-level reset; ambiguous or expired
windows make those values unavailable.

## Privacy

Primary and admin API keys are stored in the Home Assistant config entry, used
only against Mistral endpoints, and never logged.

The primary API key and any configured admin API key are stored unencrypted (plaintext) in .storage/core.config_entries. Full Home Assistant configuration backups include this file; protect those backups because they contain these keys.
