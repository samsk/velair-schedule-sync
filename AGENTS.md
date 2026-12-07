# Velair heating schedule agent

Generic guide for creating and tuning heating schedules with this tool.
The goal: run several heating circuits on a heat pump so that heat goes
in during the low-tariff window, or in hours when the outdoor temperature
(and so COP) is higher, and the house then holds it through the day.

New house without `schedule.yaml`? Follow [`SETUP.md`](SETUP.md) first:
import from Home Assistant, then interview the user before writing config.
Include `collect.thermal` when produced-heat, outdoor, and room-temp
inputs exist (see SETUP Measurement / Step 3).

## Golden rules

- `schedule.yaml` is the source of truth, not the Home Assistant UI. Read
  it fully before changing anything, including `context`, `reviews` and
  `data_used`.
- **Priorities, in order:** (1) keep the target temperature (morning /
  day comfort from `expectations` and `min_temp_at` / `max_temp_at`);
  (2) do not overheat — above-target only as a short bump, not an
  all-day hold; (3) keep cost down by better COP and LT use, without
  stacking a night request the backup e-heater has to cover. A
  Cold-night e-heater measurement changes the Cold profile, not the
  Default shape. Cold may trim the early night and hold AKU only when
  the written Cold targets still hold.
- **Check a proposed schedule against measurements before editing.**
  Even when the user names clocks, setpoints, or a circuit order, compare
  that proposal with recent Home Assistant data before writing
  `schedule.yaml`: `hc-profile`, a multi-day hourly outdoor / COP /
  backup-heater curve, `tariff.lt_vs_ht`, room temperatures, supply
  setpoints, and non-heat-pump confounders (a hot buffer after a wood
  fire, a compressor lockout). If the data supports a better window or
  order, show the numbers and the trade-off and propose that alternative.
  Keep the original clocks only after the user confirms them in light of
  those numbers.
- **Any change that endangers the target** (lower `min_temp_at` /
  `morning_temp_target`, empty night LT, remove a comfort rule, or a
  schedule that fails those checks) must be **explained to the user and
  confirmed by the user** before editing yaml. Do not quietly trade
  comfort for e-heater.
- **No sharp radiator bumps after deep setbacks.** Never propose a high
  setpoint spike on radiators during cold nights after a deep cooldown
  (e.g. 15.5 °C); room influence will push requested supply temperatures
  to 45–50 °C and trigger the backup e-heater. Use continuous gentle baseline
  heat (shallow setbacks) and schedule comfort bumps at midday.
- **Report heat-hour deltas from the tool.** Every schedule or profile
  change reply must quote `python3 sync.py heat-hours --diff` (per
  circuit, per mode, per day group, in-LT / off-LT, signed). Never
  invent those numbers by hand. If there is no baseline or it is stale,
  run `heat-hours --record` before the first edit. A successful
  `apply --yes` records a new baseline.
- All house facts (entity ids, sensors, tariff, targets) live in yaml.
  The script stays generic: never hardcode entity or statistic ids,
  aliases or house numbers in code. Add sensors under `collect`, add
  constraints under `rules`.
- Make small corrections, one idea per phase. Raise or move a few nodes,
  not the whole day. Defer the next idea to the next phase and say so in
  `context.expectations` or `reviews`.
- Never run `apply-yes` (or `restore --yes`) unless the user asks for it
  in this turn. A dry-run `apply` is always safe.
- Talking to Home Assistant is read-only except through `apply` and
  `restore`. Do not change entities or automations in the HA UI or
  through the API by hand.
- Run the host CLI (`python3 sync.py`, zipapp, or `.exe`) for all sync
  work. Do not use `make` / Docker for collect, validate, show, apply, or
  other day-to-day commands (see Commands).
- Never commit `.env`, `backups/` or `schedule.yaml`. Never auto-commit.

## Tuning workflow

1. **Read** `schedule.yaml`: `context.summary`, `entity_roles`,
   `design_notes`, `expectations`, the last few `reviews`.
2. **Measure.** Run `python3 sync.py collect --since <date> --dry-run`
   first; drop `--dry-run` to append a review. Compare against
   `expectations`. For room under/overshoot, run
   `python3 sync.py compare --entity <climate> --day <day> --date YYYY-MM-DD`
   (sched vs live setpt vs actual). For whole-house loss and storage,
   run `python3 sync.py thermal --since <date> --dry-run` (UA W/K,
   cool-down tau, derived C kWh/K); read-only, no schedule change.
   Forecast pre-heat that uses these numbers is deferred.
3. **Diagnose** before editing. Check the hour-by-hour story, not just
   daily totals: setpoints, supply and tank temps, pump modulation, heat
   pump mode, outdoor temp. Prefer `collect` / `compare` / `thermal` /
   `forecast-check` for metrics; ad-hoc recorder history or states are
   fine when the CLI does not cover the question, still read-only.
4. **Note confounders** in `data_used.findings`: a house preheated before
   a deploy, a cold snap, a DHW cycle, a missed day. One day of data is a
   hint, not a verdict.
5. **Change** yaml with the edit style below. Never tune one circuit in
   isolation — see Whole-system scheduling. Then run
   `python3 sync.py validate --strict` and `python3 sync.py show` for each
   touched entity and day, and check the resolved clocks are what you meant.
6. **Dry-run** `python3 sync.py apply`. The diff must touch only what you
   intended. Unchanged circuits and automations must stay unchanged.
   Every schedule change reply shows: the new day timeline as a table (clock
   by circuit), a before/after table per changed circuit and day, and the
   heat-hour / degree-hour change from `heat-hours --diff` (also printed
   by dry-run apply). LT = any LT specifier window that day. Heat hour =
   hour with setpoint above `collect.heat_hours.base_c` (pool: on-hours).
   Degree-hours = sum of (setpoint − base) × hours.
7. **Record.** Append a `reviews` entry: `period`, `results`, `verdict`,
   `changes`. Add `data_used` findings with the period and entities.
   Bump `context.updated`.
8. **Apply** only when asked, then tell the user the backup path.

## Whole-system scheduling

Never edit one heating circuit without the rest of the heat-source timeline
in view.

- Identify roles from `context.entity_roles` / `context.house` (floors,
  radiators, accumulation/buffer, DHW, HVAC, pool). Do not assume entity
  names.
- Before changing a day, `show` that day for every circuit that shares the
  heat pump, plus DHW / high-temp automations that can stack load.
- If an accumulation (buffer) circuit exists, preserve the handoff: room
  preheat first, buffer charge last in the cheap window. State the
  handoff clocks explicitly when you change a peer circuit.
- If there is no accumulation circuit, still check every other circuit on
  the same heat source; skip only buffer-specific checks.
- Check proposed high-demand intervals against `no_overlap_above`, DHW
  duration, tariff windows, and backup-heater risk. A green `validate` is
  necessary but not enough — walk the hour-by-hour combined timeline.
- After editing, `show` every changed entity and every interacting
  circuit/automation for each affected day. Say which schedules stay
  unchanged and why the combined timeline is still safe.
- Always show the new plan as tables: day timeline by circuit, before/after
  clocks per changed circuit and day, and the `heat-hours --diff` output
  (see Dry-run step 6).
- Record that cross-circuit conclusion in `reviews` / `data_used`.

## Tuning heuristics (heat pump houses)

- Low-temp circuits (floors) are cheap to run and store heat in the
  building mass. Lead with them in the cheap window.
- High-temp requests (radiators, buffer tank, DHW) cost COP. Keep them
  apart in time (`no_overlap_above`) and keep steps small
  (`max_step_up`), or a backup electric heater may kick in.
- A small buffer tank holds little heat. If circuits pump from it while
  the compressor idles, it drains before the window ends. Preheat the
  circuits first, then charge the buffer last.
- End the preheat at the comfort target (or a little above), so rooms
  hold heat after the window. Annotate targets in
  `context.expectations`.
- A midday top-up in high tariff pays off only when the COP gain beats
  the price ratio (`tariff.lt_vs_ht`). Check it with `collect` data, per
  outdoor temperature.
- Judge results by energy per heating degree hour (kWh/HDH), COP and
  backup-heater kWh, not by raw kWh. Weather changes raw kWh.
- Treat compressor modulation and circuit-pump modulation as standard
  before/after evidence (`collect.history_metrics` or history reads).
  Avoid schedules that leave cheap or warmer hours idle and then compress
  demand into sustained 95–100% modulation later.
- Check the measured outdoor trajectory inside candidate tariff windows;
  prefer warmer hours for COP when repeated evidence supports it. Never
  assume a fixed local inflection hour, and do not optimize from one day
  alone — record variability and confounders in `data_used`.
- Preserve whole-system handoffs and overlap rules before shifting load
  earlier in a window.
- Radiators have low thermal mass. Avoid deep cooldowns (e.g. 15.5 °C
  for 8+ hours); they cause cold rooms, and when heating resumes in cold
  weather, room influence multiplies the recovery delta and spikes
  requested supply temperatures to 45–50 °C, triggering the backup
  e-heater. Prefer continuous gentle baseline heat with shallow setbacks
  (e.g. 19.5–20.0 °C night, 20.5 °C day).
- Place target temperature comfort bumps / heat-ups in the measured
  warm part of the day rather than sub-zero night hours. Do not put
  every circuit's rise on the same clock. Check the multi-day hourly
  outdoor temperature, COP, and backup-heater curve first: keep
  high-supply radiators inside the warmest hours, and let low-temp
  floors take the cooler shoulder hours when that is what keeps the
  starts apart (`stagger_rises`). Solar gain and the absence of DHW or
  buffer ramps still matter.
- Do not rank a circuit by its setpoint step, or by `C` from `thermal`
  while that `C` is whole-house UA times tau. Rank with room deficit,
  the circuit's supply setpoint, pump modulation, and room-influence
  supply add from `hc-profile`.
- Before treating an idle low-tariff hour as unused demand, check buffer
  temperature and heat-pump output for heat that did not come from the
  compressor (for example a wood fire charging the buffer).
- Set the Cold profile threshold around freezing (-1 °C) rather than
  waiting for extreme cold (-5 °C). Sub-zero air brings coil frosting,
  defrost cycles, and reduced COP; activating Cold at -1 °C pauses
  high-temp buffer ramps (AKU 24 °C) and shifts heat to midday before
  e-heater events occur.
- Heavy concrete floors (tau > 200 h) require at least 3–4 hours of
  night preheat to reach target; truncating Cold night floor preheat to
  less than 2 hours misses morning comfort. Avoid daytime shutdown holes
  (e.g. weekend 08:15–11:00) during active hours.
- When repeated cold-night evidence shows a supply request the compressor
  cannot reach (request still ~10 K above actual supply while the backup
  e-heater runs) and the schedule setpoint is already modest, offer one
  RC300 curve step before another schedule cut: design supply, max supply,
  or room influence. One curve step per phase. The user changes the panel;
  this tool only records the offer and outcome in `reviews` / `data_used`.
  Read `context.heating_curves` first.

## Config layout (`schedule.yaml`)

Start a new house from `schedule.example.yaml`.

- `context` — human notes for the next run: `summary`, `tariff`,
  `house`, `entity_roles`, `design_notes`, `heating_curves`, `data_used`,
  `expectations`. Prose except `heating_curves`, which `validate` checks
  for known keys only (not used for control yet). `house` may list
  `areas_m2` (per climate/zone) and `heated_m2` for reading thermal UA as
  W/m²K. `heating_curves` holds per-circuit panel numbers: warm/design/max
  supply, room influence, room-value offset (`room_offset_k`), design outdoor.
- `specifiers` — named time windows (`start`, `end`, `days`). A string
  value is an alias. Low-tariff windows start with `LT_`.
- `rules` — machine-checked constraints in two layers: `disable` (turn off
  a built-in by id) and `user` (house constraints). See Linters.
- `schedules` — key is a climate entity id or `group:<Name>`, value
  `{mode, temp_step, weekday: [...], weekend: [...]}` (or `all_days`).
- `collect` — metrics and ratios for `collect`. Each metric names a
  `stat` id and `agg`:
  - `state_sum` — sum of hourly `state` (counters that report per hour)
  - `change_sum` — sum of hourly `change`
  - `delta` — last minus first `state` (cumulative meters)
  - `mean` — average of hourly `mean` (measurements)
  - `state_mean` — average of hourly `state`
  Ratios use `num` / `den`; `den` may be a list to sum. A missing or zero
  `den` gives `null`. Check which agg fits a sensor by looking at its raw
  statistic rows before trusting a number.
  Optional `collect.compare.<entity>` overrides history entity / attrs for
  `compare` (defaults: climate entity, `current_temperature` /
  `temperature`).
  Optional `collect.history_metrics` pulls recorder history (not long-term
  statistics) for sensors such as modulation. Each entry needs `entity`
  and `agg` (`mean`, `min`, `max`, `hours_at_or_above` with `threshold`).
  Optional `windows` is a list of specifier names; intervals use the HA
  timezone from `/api/config`. Omit `windows` to use the full
  `--since`..now span. Results merge into the same `collect` review
  output as statistic metrics.
  Optional `collect.thermal` configures `thermal`: metric names for
  produced heat and outdoor temp, `rooms` / `tau_rooms`,
  `reference_indoor_c`, `min_days`, `min_cooldown_hours`. Read-only fit
  of UA (W/K) and cool-down tau; not used for control yet.
- `scheduler` — optional `{status_sensor, paused_state}` for `test`.
- `groups`, `profiles`, `climate_profiles`, `helpers`, `automations`,
  `legacy_disable`, `backup`.
- `profiles` — apply-time overlay into Default (`apply --profile`). Not a
  live Velair seasonal profile.
- `climate_profiles` — alternate Velair weeks selected by Home Assistant.
  Each entry has `mode`, unique `priority`, and `when`. A schedule key
  uses exactly one form: `zones` (all-day hold), `from: default` +
  `offset_c` + `entities` (Default minus a delta), `patch` (`disable` /
  `override` on top of Default), or `schedules` (own week, same shape as
  Default). Hybrid may mix forms across keys (no shared keys). Exactly
  one profile has `when.heating_season: off` and must hold the highest
  priority. A colder outdoor band needs a higher priority than every
  warmer outdoor band.
- `collect.heat_hours.base_c` — threshold for the `heat-hours` command
  (no code default; set per house).
- `helpers` — managed template sensors for seasons and profile selection.
  `forecast_sensor` (daily highs/lows, usually `sensor.legacy_forecasts`),
  season binaries, `outdoor` (bias while a Forecast.Solar power-now sensor
  is above `min_w`), `bands` (one `binary_sensor.velair_band_<key>` per
  outdoor climate profile from today/tomorrow lows plus live outdoor), and
  `sensor.velair_profile` enum. Apply labels every helper `managed` and
  `velair-sync`.
- `automations.<name>` — required `type`:
  - `outdoor_gate`: `entity`, `outdoor_sensor`, `min_outdoor_c`
    (optional `id`, `fallback_script`, `alias`, `labels`)
  - `time_switch`: `id`, `triggers` (`at` specifier token + `weekday`
    list; optional `entity` + `temp_sensor` + `below_c`, `alias`,
    `labels`)
   - `season_select`: `id: velair_season_select`, `heating_season`,
     `outdoor`. Copies `helpers.profile_sensor` onto `select.velair_mode`.
     Optional `forecast` stays for notes / `forecast-check` and no longer
     chooses the mode. Never activates profiles from `apply` itself.
   - Every managed automation always gets labels `managed` and
     `velair-sync` (plus any yaml `labels`).
- `reviews` — append-only log, written by `collect` or by the agent.

## Seasonal climate profiles

- Read `climate_profiles`, conditions, priorities, and the last
  profile-related review before changing them.
- Treat `schedules` as Default and `climate_profiles` as alternate Velair
  profiles. Never use the existing `profiles` key for live seasonal
  profiles.
- Evaluate conditions by descending explicit priority. Off season must
  remain highest; Default is the final fallback.
- Keep profile changes small: one band, offset, hold, patch, or own week
  per phase. Do not silently alter Default schedules while tuning a
  profile.
- Run `python3 sync.py validate --strict`, then
  `python3 sync.py show --climate-profile cold --entity climate.hc2 --day mon`
  (and every affected key). Confirm clocks, snapped temps, expanded
  groups, and the priority winner.
- Dry-run `python3 sync.py apply` and verify only intended Default,
  profile, mode, and managed automation diffs. Apply must not activate,
  delete, or restore a profile. `apply --profile Summer` skips
  climate_profiles.
- Never run `apply-yes` unless asked in that turn. Record active profile,
  thresholds, priority, period, and result in `reviews` / `data_used`.
- Outdoor bands follow daily forecast lows on `helpers.forecast_sensor`
  plus corrected live outdoor (`helpers.outdoor`). A mild afternoon does
  not clear a band while that day's low is still at or below the threshold.
  Sun-exposed outdoor sensors use a Forecast.Solar "Estimated power
  production - now" gate on the same face (not `sun.sun`); see SETUP.md.
  Check `sensor.velair_profile` / Cold at LT start on forecast-cold nights.

## Schedule nodes

- Node: `{time, temp?, hvac_mode?, preset_mode?}`. Missing `temp` means
  "no change" (preset-only). `hvac_mode: "off"` pauses temp checks.
- `time` is a clock `HH:MM` or a specifier expression:
  - `NAME+H:MM` — offset after the window start (`+` is always from start)
  - `NAME-H:MM` — offset before the window end (`-` is always from end)
  - `NAME.start` / `NAME.end` — the boundaries (further `+`/`-` allowed)
  - bare `LT+`/`LT-` — only when exactly one `LT_` window covers that day
- A ramp node auto-expands into stepped nodes. Anchor on **either** `by`
  (end-anchored) or `time` (start-anchored), never both:
  `{ramp_to, by|time, step_c?, every?}`. `step_c` defaults to the entity's
  `max_step_up` limit, so a ramp can never break the step rule.
- Resolver snaps temps to `temp_step`, rounds times to the 15-minute grid
  (`.end` setbacks floor, all else ceil), and sorts each day.
- A window that crosses midnight (`22:00`-`06:00`) puts its late nodes on
  the same calendar day's evening. Weekend days reset at `00:00`, so give
  them an explicit `00:00` node.

## Linters (run by `validate` and before every `apply`)

- Built-in: `grid_15min`, `unique_times`, `temp_bounds`,
  `temp_step_multiple`, `ramp_geometry`, `rule_threshold_sanity`,
  `midnight_transition`, `cycle_closed`, `noop_nodes` (warn),
  `config_schema` (collect + automation types).
- User rule types: `max_step_up` (`limit_c`, `min_gap_minutes`,
  `window_c`/`window_minutes`), `max_temp_outside` (`windows`, `above_c`),
  `no_overlap_above` (`above_c` scalar or per-entity map, plus
  `automations` with required `duration_minutes`), `forbid_node_keys`,
  `min_temp_at` / `max_temp_at` (`at` clocks or specifier tokens, `min_c`
  / `max_c` scalar or per-entity map, optional `climate_profile`,
  optional `severity: warn`). Tokens whose specifier misses the day are
  skipped. Prefer `NAME-0:15` over `.end` when an end setback is allowed.
  `stagger_rises` (`entities` in start order, `min_rise_c`,
  `min_gap_minutes`, optional `days`, `between.start` / `between.end`
  with end exclusive and no midnight wrap, optional `climate_profile`,
  optional `severity`). A circuit a profile does not own still uses its
  Default week. Equal gap passes; a smaller gap or a reversed order fails.
- Add or tighten constraints in the `rules` block, never in the script.
- If a linter blocks a change, fix the schedule, not the rule. Relax a
  rule only when the user agrees, and write the reason in `reason`.
- `validate --strict` promotes warnings to errors.

## Climate Scheduler notes (v1.15)

- Schedules live on named groups; a single entity becomes an auto group
  named after its friendly name.
- Profiles are **global**. Each circuit needs its own active profile, or
  every group sharing `Default` gets the same nodes. `apply` creates and
  activates a `velair_<slug>` profile per circuit automatically.
- `get_schedule` / `get_groups` return node lists as JSON strings per day.

## Edit style

- Move specifier offsets or the specifier window instead of pasting new
  clock times.
- Keep each day sorted by intent (window start to window end) so diffs
  read well.
- Append `reviews` (verdict and what changed); never delete earlier
  `reviews` or `data_used`.
- When you change resolved output that a golden test covers
  (`tests/expected_*.txt`), update the golden file in the same change.

## Commands

### How to run

Work from the directory that holds `schedule.yaml` and `.env`. Resolve the
CLI once per session, then use the same argv shape for every subcommand:

- **Source checkout (this repo / Cursor default):** `python3 sync.py …`
- **Zipapp:** `python3 dist/velair-schedule-sync.py …` or any downloaded
  `velair-schedule-sync.py`
- **Windows exe:** `.\velair-schedule-sync.exe …` when that is what the
  house uses

Do **not** use `make` or `docker compose` for `collect`, `compare`,
`thermal`, `hc-profile`, `forecast-check`, `validate`, `show`, `test`,
`apply`, `backup`, or `restore`. Each `make` starts a container (latency and
socket/permission friction). If Docker fails, switch to the host CLI
above; do not chase `sudo make` or alternate sockets unless the user asks.
Prefer those subcommands for metrics over one-off `lib.ha` / raw API
scripts. Ad-hoc HA history or states stay OK for diagnosis when the CLI
does not cover the question (still read-only).

Examples (checkout form; zipapp/exe take the same flags):

```
python3 sync.py validate --strict
python3 sync.py show --entity climate.hc1 --day mon
python3 sync.py show --climate-profile cold --entity climate.hc2 --day mon
python3 sync.py compare --entity climate.hc2 --day sat --date 2026-11-21
python3 sync.py test
python3 sync.py collect --since <date> --dry-run
python3 sync.py collect --since <date>
python3 sync.py thermal --since <date> --dry-run
python3 sync.py hc-profile --since <date>
python3 sync.py heat-hours [--diff | --record]
python3 sync.py forecast-check [--bias-days 12]
python3 sync.py apply
python3 sync.py apply --yes
python3 sync.py restore backups/<file>.yaml
python3 sync.py mcp
```

`make` / `docker compose` are **maintainer-only** (not for agents or
day-to-day tuning): `make check`, `make pack`, `make pack-windows`,
optional HA compose. Do not use them for collect or apply loops.

Connection comes from `.env` (`HA_URL`, `HA_TOKEN`) or `--url`/`--token`.
Global flags such as `--config` go before the subcommand.
