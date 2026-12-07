# Changelog

All notable changes to this project are documented in this file.

## [Unreleased]

### Added

- Read-only `hc-profile` command and MCP tool: room deficit, supply
  setpoint, and pump run per circuit. Capacity from `thermal` is labeled
  house UA times tau and is not a rank.
- User linter `stagger_rises` (ordered daytime starts, minimum gap,
  clock window, optional climate profile).
- AGENTS: check a user-proposed schedule against measurements before
  editing, and do not rank a circuit by its setpoint step.
- Standalone Windows x64 executable (`make pack-windows`), built under
  Wine with Docker Compose. No Python installation needed on Windows.
- README Windows setup: `.exe` init, Claude Desktop / Claude Code config,
  SmartScreen note.
- User linters `min_temp_at` / `max_temp_at` (clocks or specifier tokens,
  optional `climate_profile`, optional `severity: warn`).
- Hybrid `climate_profiles`: hold `zones` plus offset `entities` in one
  profile (no shared keys).
- Climate profile `patch` (`disable` / `override` on Default) and
  `schedules` (own week); hold and offset stay as shortcuts.
- `heat-hours` command with baseline diff (`--diff` / `--record`), apply
  dry-run print + record-on-apply, MCP tool, and `collect.heat_hours.base_c`.

### Changed

- Frozen exe house paths use `sys.executable`; bundled docs use
  `sys._MEIPASS`.
- `make pack-windows` uses the Compose binary fallback so `sudo make`
  still works without the Docker Compose plugin.
- MCP stdio accepts newline-delimited JSON (and still Content-Length).
- AGENTS/SETUP default agents to host `python3 sync.py`, zipapp, or
  `.exe` for collect and day-to-day sync; `make` stays maintainer Docker
  only.
- AGENTS: priority order (target, no overheat, cost/COP/LT); heat-hour
  deltas must come from `heat-hours --diff`; changes that endanger the
  target need explain + user confirm.

## [0.3.0] - 2026-12-03

### Added

- Platform-neutral zipapp `dist/velair-schedule-sync.py` (`python
  scripts/pack.py` / `make pack`): pure Python only, vendored PyYAML,
  stdlib MCP stdio server (`mcp` command) and `init`.
- Agent tools over the existing CLI (`read_file`, `edit_schedule`,
  validate/show/compare/collect/thermal/apply dry-run, …) with path and
  live-apply guards.
- README rewritten for non-technical setup (goal, goals list, Claude
  Desktop / Claude Code).
- `helpers` block: managed season binaries, `sensor.velair_outdoor_effective`,
  one `binary_sensor.velair_band_<key>` per outdoor climate profile, and
  `sensor.velair_profile` enum (labels `managed` + `velair-sync`).
- SETUP guidance to import Forecast.Solar power-now sensors and configure
  a matching plane when the outdoor sensor is sun-exposed.
- `make forecast` / `forecast-check` read-only decision check (optional
  `--bias-days`), including helpers outdoor / band / profile when present.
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

### Changed

- Recorder statistics use the stdlib websocket client; the `websockets`
  package is removed. App runtime needs no pip packages; pytest lives in
  `requirements-dev.txt`.
- House paths resolve beside `sys.argv[0]` so the zipapp reads
  `schedule.yaml` / `.env` next to the downloaded file.
- Managed automations always get HA labels `managed` and `velair-sync`
  (plus any yaml `labels`).
- `season_select` copies `sensor.velair_profile` onto `select.velair_mode`
  (profile state + 15 min poll). Outdoor bands hold through mild afternoons
  while the daily forecast low stays at or below the threshold.
- Sun-exposed outdoor bias uses Forecast.Solar "power now" for the same
  face as the sensor (not `sun.sun`).
- SETUP asks for RC300 heating curves; AGENTS offers one panel curve step
  before another schedule cut when supply request stays unreachable.
- `context.heating_curves` schema (including `room_offset_k`) checked by
  validate; values are documented only, not used for control yet.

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
