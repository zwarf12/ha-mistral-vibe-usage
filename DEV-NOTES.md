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

### 2026-12-18 — Subtask D DONE — commits a30d023, 9b0d835, 2af12cb
- Delivered: helpers.py (pure Decimal pace math), coordinator.py (primary+admin,
  retry clamp [60s,24h] both HA paths, admin first-refresh retry preservation),
  __init__.py (runtime_data, one device/customer, guarded legacy listener, admin
  failure isolation), sensor.py (20 primary + 5 admin sensors), binary_sensor.py (3).
- Findings: D-F1 unbounded Retry-After (FIXED clamp), D-F5 native-HA initial admin
  429 ignored (FIXED), D-F2 TOTAL w/o last_reset corrupts statistics (FIXED via
  unavailability - dynamic state_class prototyped and REJECTED: transition
  counterexample), D-F3 unvalidated currency units (FIXED 3-uppercase gate),
  D-F4 oversized numbers crash state validation (FIXED bounds incl. Decimal
  copy_abs magnitude check after float-rounding edge found in re-review).
- Final verifier: PASS, 73/73 functional tests on HA 2025.1.4 (28 entities with
  admin key, 23 without; degraded budget; admin isolation; retry matrices;
  currency/number guards; helpers math; unload; options reload).
- F-test caveat recorded: suggested_display_precision does NOT round stored state
  (assert the full-precision synthetic usage state, not its display-rounded form;
  the synthetic half-elapsed window has a days state of "14.0").

### 2026-12-18 — Subtask E DONE — commits d62dbfe + copy fixes
- strings.json + translations/en.json byte-identical, literal English, all keys
  cross-checked against Python (25 sensor + 3 binary + flow keys incl.
  already_in_progress). Review found 3 LOW copy issues, fixed: admin names now
  "(latest day)", options copy says primary-only interval + admin fixed 6h,
  missing_permission text covers both primary and admin contexts.

### F CONSOLIDATED CHECKLIST (all review-driven additions; F.md + this list are binding)
1. Test venv: pytest-homeassistant-custom-component==0.13.205 + pycares==4.4.0
   (newer pycares breaks HA 2025.1.4 teardown). Add pycares pin to
   requirements_test.txt if the failure reproduces.
2. aioclient_mock CANNOT prove allow_redirects=False (discards kwarg) - spy on
   session.get or use a real loopback aiohttp server for the redirect regression
   (target never hit, no x-api-key/Authorization forwarded, MistralResponseError
   with the 3xx status).
3. 3xx -> MistralResponseError -> config flow maps "unknown" (not cannot_connect),
   coordinator maps UpdateFailed.
4. MAX_RESPONSE_BYTES == 10485760: exact-cap valid JSON accepted; cap+1 rejected
   via BOTH declared Content-Length (early, body not iterated) and chunked
   streaming routes; status==200 on the error.
5. Boundary timestamps 0001-01-01T00:00:00+01:00 / 9999-12-31T23:59:59-01:00 ->
   field-specific MistralResponseError. NAIVE timestamps are ACCEPTED as UTC
   (reconciliation) - only unparseable/wrong-type raise.
6. Deep JSON (b"["*10000+b"]"*10000) and deep-decimal inputs -> MistralResponseError,
   never raw RecursionError.
7. No-canary assertions scoped to caplog + FORM/ABORT results ONLY; CREATE_ENTRY
   result["data"] contains the key by design - assert field-by-field, never print.
8. Reauth 4-case reload matrix: changed+listener=1, unchanged+listener=1 (regression
   for C-F1), changed+no-listener=1, unchanged+no-listener=1; all reauth_successful;
   admin key + options preserved.
9. Abort test: pending reauth + user flow same customer -> already_in_progress on
   HA 2025.1.4 (already_configured on 2025.8+ per source - note only, cannot execute).
10. Stored states keep FULL precision (suggested_display_precision does not round):
    assert the full-precision synthetic usage state, not its display-rounded form;
    the synthetic half-elapsed window has a days state of "14.0".
11. D-fix regressions: retry sanitizer table (1->60, 86401->86400, 10**20->86400,
    invalid->None); admin first-refresh 429 interval matrix (86400->86400s, 1->60s,
    invalid->21600s, recovery restores 21600s); used sensor unavailable when
    windows=() but available with matching month window (static TOTAL + last_reset);
    currency gate (EUR ok; eur/20k-char -> monetary+pace unavailable, percentage
    available); oversized numbers unavailable (310-digit int, 256-digit, 1e9999,
    300-decimal) WITHOUT .state raising; Decimal("999999999999999.99") AVAILABLE
    (round-2 boundary regression).
12. E cross-checks: strings.json == translations/en.json byte-identical; entity
    key sets match sensor.py/binary_sensor.py; flow error/abort keys match.
13. Entity counts: 28 with admin key (20 primary + 5 admin + 3 binary), 23 without.

### Subtask F fix round 2 (FINAL) — CI reproducibility
- The pytest job pins `pip==26.3.1` before the constrained dependency install.
  PyPI metadata for that release declares `Requires-Python: >=3.10`, so it supports
  the workflow's Python 3.12 interpreter.
- Accepted residual: the `mock-open`, `paho-mqtt`, `fnvhash`, and `PyRIC` sdists
  still resolve their build backends inside isolated builds. All 125 runtime pins
  matched a fresh freeze byte-identically; full hermetic builds
  (`build-constraints`/hashes) are accepted as out of scope for this repo.

### 2026-12-18 — Subtask F DONE — commits 5ea789a, df950d9, 4fdc732
- Delivered: 276 tests (conftest, test_api, test_helpers, test_config_flow,
  test_sensor, test_translations, test_const, test_assertion_safety),
  requirements_test.txt (+pycares pin), constraints-test.txt (125 pins), CI
  updates (constraints install, pip pin, --show-capture=no).
- Review round 1 (mutation testing): 8+13 coverage gaps found (mutants surviving
  184/184) - ALL fixed with new tests; privacy HIGH: fixtures used exact live
  account figures - replaced with synthetic (400.00/123.456/30.864 EUR, reset
  2027-03-01, frozen now 2027-02-15); canary-printing assertion patterns fixed
  (boolean-first, opaque parametrization, --show-capture=no, meta-tests).
- Review round 2: parametrized-header canary leak (fixed opaque scenario ids),
  vacuous meta-test exit check (fixed JUnit XML rigor), pip float (fixed pip
  pin 26.3.1; sdist build-backend residual accepted+documented).
- Final verifier: PASS 8/8 - 276 passed in fresh AND existing venv, constraints
  byte-identical freeze, all 13 checklist items covered, zero live-value matches,
  zero canary leaks in failure output, scope clean.
- REMAINING BEFORE PUSH: git history still contains live-derived values in
  intermediate commits (tests + DEV-NOTES) - final history sanitization required
  (nothing pushed yet; no remotes configured).

### M5 fix round 1 — accepted residuals and fixes

M5-1 accepted residual (old HA): on HA versions without native ConfigEntryNotReady.retry_after propagation (source-verified 2024.12.5, executed 2025.1.4), an initial primary 429 does not honor Retry-After. HA uses 5/10/20/40/80-second base setup-retry delays plus 0.05-0.50s jitter, capped at ~80s between attempts; during startup it may retry on EVENT_HOMEASSISTANT_STARTED without backoff. Bounded but not Retry-After compliant. Integration-owned timers were prototyped and rejected (duplicate/accumulating retries or unsafe LOADED-with-no-entities semantics). HA 2026.12+ source has native propagation. Raising the minimum HA version is the clean alternative - deferred as a compatibility decision.

M5-3 accepted residual (v0.1.0): rotating the admin key requires removing and re-adding the integration; have both the primary and replacement admin keys available. Full admin-key reconfigure is planned for a later release. The mitigation is credential-safe category logging on initial failure and each success-to-failure transition; repeated failed polls stay silent.

Summary of fixes 1-5:
- FIX 1 (M5-2): gathered primary and Admin endpoint failures now use one ordered reducer; auth outranks rate limits, rate limits retain the maximum sanitized retry delay, and only a sole budget 403 degrades.
- FIX 2 (M5-4): nullable PAYG/enterprise flags preserve missing and null values as None, while explicit false remains false and binary sensors retain budget-first fallback semantics.
- FIX 3 (M5-5): string native states over HA's 255-character limit become unavailable instead of being truncated or raising during entity writes.
- FIX 4 (M5-6): week and 5h inner-window percentages now inherit the containing budget's usability gate, including zero and null window values.
- FIX 5 (M5-3 mitigation): Admin failures log only allowlisted categories on initial failure and success-to-failure transitions, without exception text, tracebacks, keys, or repeated-poll spam; admin key rotation remains remove/re-add in v0.1.0.

### 2026-12-18 — FINAL: history sanitized, delivery ready
- M5 final review: 7 findings -> FIXED: deterministic multi-endpoint error
  reduction (auth > max sanitized 429 > precedence; admin gather
  return_exceptions), tri-state PAYG flags (bool|None, binary sensor fallback
  on None), 255-char string-state guard, inner-window usable gate, admin
  category logging + non-MistralError safe handling in both coordinators.
  ACCEPTED+DOCUMENTED: M5-1 old-HA initial primary 429 (HA backoff caps ~80s;
  timer workarounds prototyped and rejected), M5-3 admin key rotation
  (remove/re-add in v0.1.0; reconfigure flow planned later).
- Final verifier: 353/353 tests PASS in fresh AND existing venv (HA 2025.1.4),
  constraints byte-identical, integrated HA probe PASS (23/28 entities, exact
  synthetic states, primary-401 reauth, admin isolation), scope/manifests PASS.
- History sanitization: squashed dirty range (E-F-M5) into one clean commit on
  top of clean A-D history; reflog expired + gc prune; verified zero live-value
  matches across ALL reachable commits, old objects unresolvable, HEAD tree
  byte-identical to the verified state. 13 commits total.
- DELIVERY CHECKLIST for owner (zwarf12): 1) make repo public (HACS action
  auto-activates via the workflow condition); 2) push master to
  github.com/zwarf12/ha-mistral-vibe-usage (deploy key already added);
  3) create release tag v0.1.0 (manifest version 0.1.0); 4) optional: submit to
  hacs/default catalog (separate PR, requires public repo + passing actions);
  5) replace placeholder brand icon with real Mistral branding if desired.
