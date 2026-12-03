# velair-schedule-sync

The goal is to optimize heating, especially on a heat pump: run at a
better efficiency (COP), make the best use of the low-tariff (cheap)
hours, and keep the energy cost down. The house takes heat in those
windows, then holds it through the day.

This is a continual process, not a one-time setup. An assistant you
already use (Claude Desktop or Claude Code) helps with the scheduling
decisions, which get hard when several heating circuits share one heat
pump. The plan lives in one file. Nothing is sent to the heat pump until
you say so.

## Goals

- Run the heat pump at a better COP, in the low-tariff hours, and cut the
  energy cost.
- Keep tuning. Measured results lead to the next small change, with the
  assistant doing the scheduling work.
- Handle several circuits together: floors, radiators, buffer, hot water,
  so they do not fight over the heat pump.
- Store every circuit and the safety rules in one file.
- Refuse to push a live schedule unless you run that command yourself.
- Run as one Python file on Windows, Mac, or Linux, with no Docker and no
  extra packages.

## What you need

- Home Assistant with [Velair](https://github.com/cgonfer/velair) (or
  Climate Scheduler)
- Claude Desktop or Claude Code
- Python 3.12 on your computer
- The file `velair-schedule-sync.py` (same file on every OS)

## Setup

1. Save `velair-schedule-sync.py` in a folder you will keep (for example
   `Documents/velair`).
2. In that folder run:

   ```bash
   python velair-schedule-sync.py init
   ```

   This creates `schedule.yaml` and `.env` only when they are missing.
3. Edit `.env` and set your Home Assistant address and long-lived token:

   ```
   HA_URL=http://homeassistant.local:8123
   HA_TOKEN=...
   ```
4. Point Claude at the file (no token in this config).

   Claude Desktop — path differs per OS:

   ```json
   {
     "mcpServers": {
       "velair": {
         "command": "python",
         "args": ["C:/path/to/velair-schedule-sync.py", "mcp"]
       }
     }
   }
   ```

   On Linux or Mac use a POSIX path instead of `C:/...`.

   Claude Code:

   ```bash
   claude mcp add velair -- python /path/to/velair-schedule-sync.py mcp
   ```
5. Ask Claude to read `AGENTS.md` and help tune the schedule.
6. When you agree with a dry-run, you push it yourself:

   ```bash
   python velair-schedule-sync.py apply --yes
   ```

## [Velair](https://github.com/cgonfer/velair)

Velair is the local-first HA integration that runs weekly climate
schedules. This project adds a config-as-code layer on top: one
versioned file for circuits, tariff windows, design notes, and linked
automations; named low-tariff windows; linters; and an AI loop through
`AGENTS.md`, `collect`, and `reviews`.

## For developers

Source of truth for code is `sync.py` + `lib/`. The release artifact is a
platform-neutral zipapp (pure Python + text only):

```bash
python scripts/pack.py
# -> dist/velair-schedule-sync.py
```

`make` / Docker Compose is for tests and an optional local Home
Assistant only:

```bash
make build
make check
make validate ARGS='--strict'
make apply
make apply-yes
make help
```

Runtime needs no pip packages (`yaml/` is vendored pure-Python PyYAML).
Dev tests use `requirements-dev.txt` (pytest).

See `AGENTS.md` for the agent tuning brief and `SETUP.md` for a new
house.
