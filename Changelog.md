# Changelog

All notable changes to this project are documented in this file.

## [Unreleased]

### Changed

- Managed automations always get HA labels `managed` and `velair-sync`
  (plus any yaml `labels`).
- `season_select` always re-evaluates (outdoor state + 15 min poll) and
  builds one `{key}_stable` wait per outdoor `climate_profiles` band so
  Default and step-downs work without hardcoded Cold/−5 logic.
- SETUP asks for RC300 heating curves; AGENTS offers one panel curve step
  before another schedule cut when supply request stays unreachable.
- `context.heating_curves` schema (including `room_offset_k`) checked by
  validate; values are documented only, not used for control yet.

### Added

- `season_select` sun-exposed / additional outdoor sensors (min of
  corrected readings) and forecast-driven Cold entry/hold with named
  strength levels; `make forecast` / `forecast-check` read-only decision
  check (optional `--bias-days`).
- `make thermal` / `collect.thermal`: read-only daily UA (W/K) and
  cool-down tau fit with derived storage C (kWh/K); schema, tests, and
  AGENTS tuning step. No schedule or control use yet.
- SETUP / example schedule: configure `collect.thermal` on new houses when
  produced-heat, outdoor, and climate room temps are available.
- `context.house.areas_m2` / `heated_m2` document per-circuit floor area for
  reading thermal UA as W/m²K (SETUP + example).
- `schedule.example.yaml` covers heating_curves (incl. `room_offset_k`),
  `history_metrics`, `compare`, `thermal`, Cold hold + Off season profiles,
  and automation `labels`.
- `collect.history_metrics`: windowed recorder-history aggregations
  (`mean` / `min` / `max` / `hours_at_or_above`) merged into collect
  reviews; schema validation and tests.
- AGENTS guidance for compressor/pump modulation evidence, avoiding
  idle-then-max load shape, and preferring warmer LT hours from measured
  outdoor trends (no fixed inflection hour).
- `compare` CLI / `make compare`: resolved schedule temps vs HA history
  (live setpt and actual), with optional `collect.compare` overrides.
- AGENTS whole-system scheduling rule: never tune one circuit in
  isolation; check peer circuits and accumulation handoff.
- Seasonal Velair `climate_profiles`: derive alternate weeks from Default
  (offset) or all-day holds (off season), with explicit priorities.
- `season_select` automation type that picks `select.velair_mode` from
  heating-season and outdoor conditions (both outdoor edges; no HA-start
  select).
- Apply upserts Velair profiles and modes without activating, selecting,
  or deleting them; `apply --profile` skips climate-profile push.
- `show --climate-profile` and strict schema/lint for profile derivation,
  reserved mode names, and priority rules.
- Backup records profiles, modes, and active profile ids.
- AGENTS.md guidance for seasonal profile tuning.

## [0.2.0] - 2026-11-17

### Added

- Top-level `collect` metrics/ratios and review append workflow.
- Automation and collect config schema validation.
- Expanded `schedule.example.yaml` and heat-pump tuning guidance in
  `AGENTS.md`.

### Changed

- Makefile picks the available Docker Compose binary.
- `export_payloads.py` resolves automation time triggers.
- README clarifies purpose and setup (copy example config).

## [0.1.1] - 2026-11-16

### Added

- Automation label create/attach for managed automations.
- Stronger TUV charge automation conditions and actions.
- Optional local Home Assistant via `compose.ha.yaml`.
- Velair websocket API helpers and fake-HA blackbox tests.
- Docker `make` targets for validate, show, apply, restore, and check.

### Changed

- Sync path uses Velair services with clearer error handling.

## [0.1.0] - 2026-11-15

### Added

- Initial schedule resolve/lint/apply toolchain around `schedule.yaml`.
