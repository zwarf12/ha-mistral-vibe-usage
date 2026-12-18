# DEV-NOTES.md — Mistral Vibe Usage

## Current TODO / open problems
- M3 in progress: 6 parallel planner subagents (A scaffold, B api, C config flow,
  D coordinator+sensors, E translations, F tests). Then M4 sequential implementation
  A→B→C→D→E→F, each with redteam×3 + verifier review loop. Then M5 final review.
- Test harness pin for Python 3.12 still to be determined (subtask F).

## Log

### 2026-12-18 — Subtask B (api.py) implemented; reconciliation note
- api.py created per plan B; import/__all__ (19 names) + parser smoke tests +
  mocked-transport smoke tests all PASS (headers, timeout, status-before-body,
  admin auth, 404-only route fallback, analytics aggregation, Retry-After,
  budget-403 degradation).
- RECONCILIATION (B vs F plan conflict): naive timestamps are treated as UTC
  (B plan, defensive parsing) — F.md's "naive timestamps raise" expectation is
  OVERRIDDEN; F must assert naive→UTC-assumed and only unparseable/wrong-type
  timestamps raise MistralResponseError. Live API always returns Z-suffixed
  timestamps, so this is defense-in-depth only.
- aiohttp installed --user --break-system-packages for local verification only
  (HA provides it at runtime; manifest requirements stay []).

### 2026-12-18 — Subtask A (scaffold) DONE — commit 3af966e (single clean root)
- Delivered: hacs.json, manifest.json, const.py, README.md, LICENSE, validate.yml
  (+dependabot.yml), brand/icon.png (generated 256x256 bolt), pyproject.toml,
  requirements_test.txt (pin 0.13.205), .gitignore.
- Review loop round 1: 8 findings -> REAL: F1 (hacs/action rejects private repos;
  fixed with job-level if: github.event.repository.private == false), F8 (console
  pytest cannot import custom_components; fixed with pythonpath=["."]), F5 (docs
  sanitization), F6 (gitignore hygiene + untrack .vibe), F7 (action SHA pins +
  Dependabot). DISPROVED: F2/F3 (intermediate CI red states - resolve by first
  push sequencing), F4 (wheel artifact irrelevant to HACS install).
- Review loop round 2 (on fixes): G1 (official validators execute mutable GHCR
  images - REAL but risk-ACCEPTED with persist-credentials:false + documentation;
  custom digest-pinned wrappers rejected because HACS catalog docs require the
  official actions), G2 (sensitive data in git history - fixed by orphan-root
  history rewrite + reflog expire + gc; verified old objects unresolvable, no
  sensitive patterns in any reachable blob, tree byte-identical), G3 (file-wide
  yamllint exemption - fixed with per-line disable-line comments; note yamllint
  has no disable-next-line).
- Final verifier: PASS all 12 checks. Open accepted risks: mutable validator
  images upstream (documented); HACS job skips while repo is private (by design,
  auto-activates on public).

### 2026-12-18 — M3 complete: 6 plans delivered, cross-subtask conflicts reconciled
- All planners done (A scaffold, B api, C config flow, D coordinator+sensors,
  E translations, F tests). Detailed per-subtask plans held by the orchestrator outside
  this repo; decisions consolidated in AGENTS.md.
- F verified via PyPI: pytest-homeassistant-custom-component==0.13.205 is the
  newest py3.12-compatible harness (pins HA 2025.1.4); 0.13.206 needs py3.13.
  No Dockerfile change / container restart needed.
- Compatibility facts verified against HA wheels: OptionsFlowWithReload only in
  HA 2025.8+; MONETARY in 2024.12+ (TOTAL only); UnitOfRatio only 2026.7+;
  UpdateFailed retry_after native only 2025.12+.
- Decisions: C owns config_flow.py only, D owns __init__.py incl. guarded legacy
  listener; budget 403 hard-fail at setup / degrade at runtime; reauth
  listener-safe branch approved; elapsed clamped at 0; single CI workflow
  validate.yml; admin polls 6h w/ 7-day lookback; one device per customer;
  fetched_at is the "now" source for derived sensors; pace requires unique
  month-window reset match else unavailable.

### 2026-12-18 — Research & classification
- Task classified MULTIPLE (greenfield HACS integration, 6 subtasks).
- Endpoint behavior was live-verified with a real key (read-only GETs); account values
  omitted - use synthetic fixtures. Verified endpoints: whoami / billing/subscription /
  billing/budget.
- Discovered endpoints from installed Vibe CLI package: vibe/app_server/_billing.py;
  public billing API paths `billing/subscription`, `billing/budget` under api_base + `/v1`;
  auth = `Authorization: Bearer <key>` (platform_auth/_api_key.py).
- Official docs: endpoints now documented under "Beta Billing"
  (docs.mistral.ai/api/endpoint/beta/billing, openapi.yaml). Admin API is
  Enterprise-only; standard key → 401 {"detail":"Invalid API Key"} (verified).
- Key nuances found via research subagents: windows[] can contain month/week/5h
  inner windows; usage_percentage may exceed 100 (PAYG); 403 = permission OR no
  seat; `merged` field undocumented (ignore); /admin/usage inner row schema
  unstable (no cost sensors from it); spend-limit deprecated → spending-cap;
  analytics route drift /vibe/usage/... vs /vibe/code/usage/... (try both).
- Pace math: third parties either refuse (ai-usagebar) or hardcode 30d (PhoneBox,
  wrong). Decision: derive exact window start from window name (calendar month /
  7d / 5h).
- HA architecture research: runtime_data typing, two coordinators (primary+admin),
  config flow with key validation + reauth, unique_id=customer_id, MONETARY/
  TIMESTAMP sensor semantics, translations/en.json literal text, manifest key
  order, HACS brand icon at brand/icon.png, CI = hacs/action + hassfest + pytest.
- Container constraint discovered: Python 3.12.3 → current pytest-homeassistant
  needs 3.14; must pin legacy pytest-homeassistant-custom-component compatible
  with HA ≤2025.1, and write integration code with wide-compat APIs.

### 2026-12-18 — M2 big-picture approved by user
- Repo identity: https://github.com/zwarf12/ha-mistral-vibe-usage.
- Admin API support: INCLUDED in v0.1.0 (stable sensors only: rate limits +
  daily vibe token analytics; no /admin/usage cost rows).
- Brand icon: generate placeholder programmatically.
- Contracts fixed in AGENTS.md (const.py values, api.py dataclasses/exceptions,
  config entry shape, sensor key set, pace function signatures).

### 2026-12-18 — Fix round 2: validation workflow risk acceptance
- Official `hacs/action` and `home-assistant/actions/hassfest` actions execute mutable
  GHCR container images (`ghcr.io/hacs/action:main` and
  `ghcr.io/home-assistant/hassfest:latest`) even when action refs are SHA-pinned.
  Accepted risk for this validation-only workflow (`contents:read`, no secrets, no
  `pull_request_target`). Mitigations: full-SHA action pins, weekly Dependabot, and
  `persist-credentials: false` on checkout. Residual risk: the images themselves are
  mutable upstream and the HACS action receives `github.token` by default. Custom
  digest-pinned wrapper steps were considered and rejected because HACS catalog
  submission docs require the official actions.

### 2026-12-18 — Subtask B fix round 1: B-F3 accepted residual
- B-F3 accepted as low residual risk: `from None` suppresses display but retains
  `__context__`; standard HA traceback logging (`homeassistant.util.logging.log_exception`,
  `logger.exception`) does not recursively `repr()` `__context__` and was verified
  canary-free on HA 2025.1.4. `allow_redirects=False` removes the demonstrated
  `TooManyRedirects` vector; consumers must not log `repr()` of exception chains.

### 2026-12-18 — Subtask B fix round 2 (FINAL): GZ accepted residual
- MAX_RESPONSE_BYTES limits bytes delivered to the JSON parser, not peak allocator memory or parsed-object size. On aiohttp 3.11.11 (HA 2025.1.4 pin), automatic decompression can transiently exceed the cap before rejection (measured up to ~141 MiB peak for a 64 MiB gzip bomb); aiohttp 3.14 bounds each decompression step. Accepted for the fixed, trusted HTTPS Mistral endpoints; revisit if endpoints ever become untrusted or if the cap is intended as a hard peak-RAM guarantee. Custom bounded-decompression prototype rejected: +80 lines of security-sensitive state machine (multi-member gzip, flush() not an output bound, deflate sniffing) for no new trust boundary.

### 2026-12-18 — Subtask B fix round 2 done; note for subtask F
- Fixes: del chunks after join (memory), getattr(response, "content_length", None)
  (HA test-mock compat). GZ gzip-decompression-before-cap accepted+documented.
- IMPORTANT for F: when creating the test venv with
  pytest-homeassistant-custom-component==0.13.205, newer transitively-resolved
  pycares versions cause an unrelated HA 2025.1.4 teardown-thread assertion.
  Pin pycares==4.4.0 in the test venv (add to requirements_test.txt if the
  failure reproduces in F's environment).
- F plan updates needed (from B fix reviews): (1) aioclient_mock cannot prove
  allow_redirects=False (it discards the kwarg) - F must spy on session.get or
  use a real aiohttp test server for the redirect regression; (2) 3xx now maps
  to MistralResponseError -> C maps to "unknown" (not cannot_connect), D to
  UpdateFailed; (3) assert MAX_RESPONSE_BYTES=10485760 exact-cap accept /
  cap+1 reject via both Content-Length and chunked routes; (4) boundary
  timestamps -> field-specific MistralResponseError; (5) naive timestamps are
  ACCEPTED as UTC (reconciliation), only unparseable/wrong-type raise;
  (6) deep-JSON and deep-decimal RecursionError -> MistralResponseError tests.

### 2026-12-18 — Subtask B (api.py) DONE — commits ba9dd82, 34a6e86, 639a956
- Delivered: full API client (~740 lines): exception hierarchy, 8 frozen dataclasses,
  pure tolerant parsers, MistralClient (Bearer/x-api-key, 10s timeout, allow_redirects=False,
  10 MiB cap, budget-403 degradation, admin route fallback).
- Review round 1 findings: redirect x-api-key cross-origin leak (REAL, fixed
  allow_redirects=False), unbounded body read (REAL, fixed 10 MiB cap), exception
  __context__ header retention (REAL but ACCEPTED low - HA logging verified safe),
  OverflowError boundary timestamps (REAL, fixed), RecursionError deep JSON (REAL, fixed).
- Fix re-review findings: gzip decompress-before-cap on aiohttp 3.11 (REAL, ACCEPTED +
  documented after adjudication - custom decoder rejected as +80 lines risky state machine
  for no new trust boundary), chunks retention during json.loads (REAL, fixed del chunks),
  content_length AttributeError on pinned HA mock (REAL, fixed getattr).
- Final verifier: PASS all checks incl. pinned HA 2025.1.4 + aiohttp 3.11.11 harness
  (2 passed with pycares==4.4.0 pin). Accepted residuals documented in DEV-NOTES.

### 2026-12-18 — Subtask C fix round 1 done; notes for E and F
- C-F1 fixed: reauth listener branch captures async_update_entry bool; schedules
  async_schedule_reload once when entry unchanged (regression test failed pre-fix,
  4/4 matrix passes post-fix on HA 2025.1.4).
- C-F3: docstring corrected (HA retains init_data; do not mutate it - prototyped
  and rejected: ghost-flow index bugs).
- C-F4: README now states keys are plaintext in .storage/core.config_entries and
  included in full backups.
- NOTE FOR E: add literal abort translation "already_in_progress": "Configuration
  flow is already in progress" to strings.json + translations/en.json (HA 2025.1.4
  emits this abort when a user flow for the same customer starts while reauth is
  pending; HA 2025.8+ emits already_configured instead; core does NOT translate it
  for custom integrations on 2025.1.4). Keep raise_on_progress default True.
- NOTE FOR F: (1) scope no-canary assertions to caplog + FORM/ABORT results only -
  CREATE_ENTRY result["data"] necessarily contains the key (assert field-by-field
  without printing); (2) add the 4-case reauth reload matrix incl. unchanged
  key/title + listener; (3) version-aware abort test: pending-reauth + user flow ->
  already_in_progress on HA 2025.1.4, already_configured on 2025.8+.
- Accepted residual (C fix re-review, LOW): rare double reload if an options update
  interleaves with a pending reauth that submits an unchanged key (listener reload +
  explicit fallback schedule). Requires concurrent administrative flows; HA setup_lock
  serializes them (no corruption, just a duplicate cycle). Coalescing/single-flight
  reload machinery rejected as disproportionate complexity. Documented, not fixed.

### 2026-12-18 — Subtask C (config_flow.py) DONE — commits 25072902, b8dc5de, b2018e4
- Delivered: user/reauth/options flows, key validation w/ 15s deadline, hard-fail
  missing_permission on budget 403 at setup, invalid_admin_auth distinct, unique_id=
  customer_id, listener-safe reauth (incl. unchanged-entry reload fix), guarded
  OptionsFlowWithReload base, scan-interval options 300..86400.
- Findings: C-F1 HIGH reauth zero-reload on unchanged entry (FIXED + regression
  tested 4/4 matrix), C-F2 already_in_progress abort untranslated on HA 2025.1.4
  (LOW; fix = E translation, noted above), C-F3 init_data retention (accepted +
  docstring), C-F4 README plaintext storage (FIXED), C-F5 F test-contract (noted),
  residual LOW concurrent-flow double-reload (accepted, documented).
- Final verifier: 19/19 functional flow tests PASS on HA 2025.1.4; ruff clean.

### 2026-12-18 — Subtask D fix round 1
- D-F1/D-F5: sanitize Retry-After for both old-HA interval fallback and native
  error attributes, and apply it to the initial Admin refresh before forwarding.
- D-F2: keep the used sensor's state_class static TOTAL; make it unavailable when
  no trustworthy tz-aware period start exists so missing context cannot corrupt sums.
- D-F3: accept only three-uppercase-letter currency codes and gate monetary/pace
  values; percentage, projection, reset, and days remain currency-independent.
- D-F4: reject non-finite, >=1e15 (a conservative product limit), or over-255-character
  numeric states at derivation and entity boundaries instead of clamping or raising.
- Policy (a): retry clamp is [60s, 24h]. The floor matches the Vibe CLI refresh
  limit; the ceiling is documented policy, so larger server values retry earlier
  than requested. Policy (b): D-F2 uses unavailability, not dynamic state_class,
  because the prototyped toggling still corrupted statistics across context
  transitions and caused state_class_removed repairs and capability flapping.
