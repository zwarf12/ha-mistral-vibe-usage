# AGENTS.md — Mistral Vibe Usage (HACS integration)

## Project goal & decisions (ultracode)

Build a HACS-default-catalog-ready Home Assistant custom integration **"Mistral Vibe Usage"**
(domain `mistral_vibe_usage`, repo `https://github.com/zwarf12/ha-mistral-vibe-usage`)
that polls Mistral's public billing API and exposes Vibe Code + API allowance sensors:
usage %, used/remaining/limit (monetary), reset timestamp, days until reset, usage pace,
projected period-end %, plan/org info, PAYG status; optional Enterprise Admin API sensors
(rate limits, daily Vibe token analytics).

## Verified API facts (do not re-research; live-verified 2026-12-18)

- Auth public endpoints: header `Authorization: Bearer <MISTRAL_API_KEY>`.
- `GET https://console.mistral.ai/api/vibe/whoami` → plan_type, plan_name
  (FREE|INDIVIDUAL|EDU|TEAM), customer_id, organization_id/name (optional),
  workspace_id/name (optional), organization_kind, api_base, vibe_base,
  primitive_access_scope, is_vibe_api_key.
- `GET https://api.mistral.ai/v1/billing/subscription` →
  {plan_name, payg_enabled, vibe_payg_enabled, enterprise}.
- `GET https://api.mistral.ai/v1/billing/budget` →
  {vibe_budget: BudgetDetail|null, api_budget: BudgetDetail|null}; BudgetDetail =
  {usage_percentage (can exceed 100 with PAYG — never clamp), initial_budget,
  currency (ISO 4217, nullable), reset_at (ISO ts), payg_enabled,
  windows: [{name, counts_for (customer|seat|user), amount, used, usage_percentage,
  resets_at (nullable)}]}. Window names: `month`, `seat_month`, `week`, `5h`.
- Budgets are MONETARY, not tokens. 401 = bad key; 403 = missing
  `see_org_inference_usage` permission OR no seat/budget (not a connection error).
- Ignore top-level `merged` (undocumented). Parse both budgets as optional/nullable.
  initial_budget <= 0 or null currency = no usable allowance (NOT 0% usage).
- Admin API (Enterprise only, header `x-api-key`): `/v1/admin/rate-limit`
  {requests_per_second, tokens_limits_by_model{model:{tokens_per_minute,tokens_per_month}}};
  Vibe analytics route drift: guide says `/v1/admin/analytics/vibe/usage/by_workspace`,
  OpenAPI says `/v1/admin/analytics/vibe/code/usage/by_workspace` (try both);
  consumed_tokens = daily per model {cached_tokens, input_tokens, output_tokens}.
  Do NOT build sensors from `/v1/admin/usage` inner rows (schema unstable);
  `/v1/admin/spend-limit` is deprecated → `/v1/admin/spending-cap` (2027-03-31).
- Polling: no documented quota on public billing endpoints; honor `Retry-After` on 429;
  Vibe CLI itself refreshes at most once per 60 s.

## Pace math rules (pitfalls from third-party projects)

- Never hardcode 30 days. Derive window start from window name:
  `month`/`seat_month` → resets_at minus 1 calendar month; `week` → minus 7 days;
  `5h` → minus 5 hours; unknown name → no pace (None).
- elapsed_fraction = (now - start) / (reset - start); projected_pct =
  usage_pct / elapsed_fraction, only when elapsed_fraction >= 0.02, else None.
- Null resets_at = unknown, not zero.

## Contracts between subtasks (all subagents MUST honor these)

### const.py (subtask A owns)
```python
DOMAIN = "mistral_vibe_usage"
CONF_ADMIN_API_KEY = "admin_api_key"
DEFAULT_SCAN_INTERVAL = 900  # seconds; options range 300..86400
WHOAMI_URL = "https://console.mistral.ai/api/vibe/whoami"
API_BASE = "https://api.mistral.ai"
SUBSCRIPTION_URL = "https://api.mistral.ai/v1/billing/subscription"
BUDGET_URL = "https://api.mistral.ai/v1/billing/budget"
ADMIN_API_BASE = "https://api.mistral.ai/v1/admin"
```

### api.py (subtask B owns) — the data contract for C, D, F
- Exceptions: `MistralError` base; `MistralAuthError` (401), `MistralPermissionError`
  (403), `MistralConnectionError` (network/5xx/timeout), `MistralRateLimitError`
  (429, carries `retry_after: int | None`), `MistralResponseError` (malformed payload).
- Dataclasses: `WhoAmI`, `Subscription`, `BudgetWindow`, `BudgetDetail`, `Budget`,
  `UsageData` (whoami + subscription + budget + fetched_at), `AdminRateLimit`,
  `VibeAnalyticsDay`.
- `MistralClient(api_key, session, admin_api_key=None)` with
  `async_whoami()`, `async_subscription()`, `async_budget()`,
  `async_get_data() -> UsageData`, and admin methods `async_admin_rate_limit()`,
  `async_admin_vibe_analytics(start_ts, end_ts)` (raise MistralAuthError clearly
  labelled admin when admin key invalid; never confuse with primary-key auth).
- Pure parsing functions (no I/O, unit-testable): `parse_whoami(payload)`,
  `parse_subscription(payload)`, `parse_budget(payload)` — tolerant of missing/null
  fields, numeric strings, >100 percentages.
- Money as `Decimal` (`Decimal(str(v))`); timestamps as tz-aware `datetime` (UTC).

### Config entry (subtask C owns; D consumes)
- `entry.data`: `{CONF_API_KEY: str, CONF_ADMIN_API_KEY: str | None}` (admin optional).
- `entry.options`: `{CONF_SCAN_INTERVAL: int}` default 900.
- `entry.unique_id` = `customer_id` from whoami (NEVER the API key).
- Entry title = organization_name or `Mistral <plan_name>` fallback.
- Reauth: validate new key, `_abort_if_unique_id_mismatch()`, update + reload.
- Config flow error keys: `invalid_auth`, `cannot_connect`, `missing_permission`,
  `unknown`, plus `invalid_admin_auth` for a bad admin key.

### Coordinator / sensors (subtask D owns)
- `entry.runtime_data` = dataclass `{client, coordinator, admin_coordinator | None}`.
- Two coordinators: primary (whoami+subscription+budget) and admin (only when admin
  key configured); admin failure must not take down primary entities.
- Entity unique_id = `f"{customer_id}_{sensor_key}"`; DeviceInfo
  identifiers `{(DOMAIN, customer_id)}`, manufacturer "Mistral AI",
  entry_type SERVICE, configuration_url "https://console.mistral.ai/".
- Sensor keys (fixed set): `vibe_usage_percentage`, `vibe_budget_used`,
  `vibe_budget_remaining`, `vibe_budget_limit`, `vibe_reset_at`,
  `vibe_days_until_reset`, `vibe_pace_per_day`, `vibe_projected_percentage`,
  `vibe_week_usage_percentage`, `vibe_5h_usage_percentage`, same set with `api_`
  prefix for the API budget (except week/5h which are Vibe-only), `plan_name`,
  `organization_name`; binary sensors `vibe_payg`, `api_payg`, `vibe_over_pace`;
  admin sensors `admin_requests_per_second`, `admin_vibe_tokens_input`,
  `admin_vibe_tokens_output`, `admin_vibe_tokens_cached`, `admin_vibe_sessions`.
- MONETARY device class guarded with `getattr` for older HA; unit = ISO currency
  from the budget (e.g. "EUR"); TIMESTAMP sensors need tz-aware datetime;
  forecast/pace sensors get NO state_class; plan/org sensors EntityCategory.DIAGNOSTIC.
- Pace/projection math as PURE functions in `helpers.py` (subtask D owns):
  `window_start(resets_at, window_name)`, `elapsed_fraction(start, reset, now)`,
  `projected_percentage(usage_pct, elapsed)`, `pace_per_day(used, start, now)`.

### Compatibility target
- Container Python is 3.12 → integration code must use WIDE-COMPAT HA APIs:
  `voluptuous` (not probatio), `PERCENTAGE` unit, `async_unload_platforms`,
  `AddEntitiesCallback`; guard 2026-only symbols with getattr. Tests use a
  Python-3.12-compatible `pytest-homeassistant-custom-component` pin (HA ≤ 2025.1);
  exact pin chosen in subtask F by inspecting PyPI metadata.

## M3 reconciliations (binding decisions after all 6 plans)
- **Reload ownership**: C owns `config_flow.py` ONLY. D owns `__init__.py` ENTIRELY,
  including the guarded legacy options-reload listener block (register exactly one
  `entry.add_update_listener(_async_legacy_reload_entry)` ONLY when
  `hasattr(config_entries, "OptionsFlowWithReload")` is False; never on HA 2025.8+).
  C's reauth uses the listener-safe branch: if `entry.update_listeners` non-empty →
  `async_update_entry` + `async_abort(reason="reauth_successful")` (listener reloads);
  else → `async_update_reload_and_abort(...)`. Never both.
- **Budget 403 policy**: initial setup/reauth HARD-FAILS with `missing_permission`;
  at runtime B's `async_get_data()` degrades to `UsageData(budget=None,
  budget_permission_denied=True)` and D makes budget sensors unavailable while
  plan/org/PAYG-fallback sensors stay available. Never reauth on a runtime 403.
- **elapsed_fraction**: clamp negative elapsed to Decimal 0; projected_percentage
  returns None below elapsed 0.02 (unchanged).
- **CI**: single workflow `.github/workflows/validate.yml` (A owns; HACS+hassfest+
  pytest jobs). F must NOT add another workflow file.
- **Test pin (F final)**: `pytest-homeassistant-custom-component==0.13.205`
  (pins homeassistant==2025.1.4, requires-python >=3.12). Verified: MONETARY exists
  in HA 2024.12+ (state classes: only TOTAL allowed); OptionsFlowWithReload absent
  before HA 2025.8; UnitOfRatio absent before 2026.7 (use PERCENTAGE);
  UpdateFailed(retry_after=...) native only in HA 2025.12+ (D uses compat subclass
  + update_interval fallback on old HA).
- **Derived sensor time source**: `UsageData.fetched_at` is "now" for
  days-until-reset/pace/projection (deterministic, no I/O in entities).
- **Admin polling**: fixed 6h interval, 7-day analytics lookback, latest day used.
- **Device grouping**: ONE device per customer_id for primary+binary+admin entities.
- **used/remaining source**: prefer the month/seat_month window's raw
  `used`/`amount` when its `resets_at` matches top-level `reset_at`; otherwise
  derive used = initial_budget × usage_percentage / 100. Remaining = limit − used,
  never clamped (negative = PAYG overage).
- **Pace period context**: require a UNIQUE month/seat_month window whose resets_at
  equals top-level reset_at; if ambiguous/expired → pace/projection/over-pace
  unavailable (do not guess).
- Detailed per-subtask plans are held by the orchestrator outside this repo; binding decisions are consolidated in this file.

## Pitfalls
- Never log or expose API keys (config flow input, attributes, diagnostics, tests).
- 403 from /billing/budget is a permission/seat issue → `missing_permission`,
  NOT `cannot_connect`, NOT reauth loop.
- Admin 401 must not trigger primary-key reauth.
- Do not clamp usage_percentage to 100 (PAYG overage is real).
- `strings.json`/`translations/en.json`: full literal English text, no `[%key:...]`
  references (custom integrations don't get core's translation pipeline).
- manifest.json key order: `domain`, `name`, then remaining keys alphabetically.
