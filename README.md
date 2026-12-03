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
- Run as one download: a Windows executable with no Python install, or a
  portable Python file. Neither needs Docker or extra packages.

## What you need

- Home Assistant with [Velair](https://github.com/cgonfer/velair) (or
  Climate Scheduler)
- Claude Desktop or Claude Code
- **Windows 10 or 11 (x64):** `velair-schedule-sync.exe`, no Python needed.
- **Mac, Linux, or Windows with Python:** `velair-schedule-sync.py` and
  Python 3.12.

## Setup

1. Save your download in a folder you will keep, such as `Documents/velair`.
   The Windows executable is unsigned, so SmartScreen may show a warning.
2. Open a terminal in that folder. For the Windows executable, run this
   in PowerShell:

   ```powershell
   .\velair-schedule-sync.exe init
   ```

   For the Python download, run:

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

   For the Windows executable, use this Claude Desktop configuration:

   ```json
   {
     "mcpServers": {
       "velair": {
         "command": "C:/path/to/velair-schedule-sync.exe",
         "args": ["mcp"]
       }
     }
   }
   ```

   For the Python download, set `command` to the absolute path to Python
   3.12 and `args` to `["/path/to/velair-schedule-sync.py", "mcp"]`.

   For Claude Code, run the line for your download:

   ```bash
   claude mcp add velair -- "C:/path/to/velair-schedule-sync.exe" mcp
   claude mcp add velair -- python /path/to/velair-schedule-sync.py mcp
   ```
5. Ask Claude to read `AGENTS.md` and help tune the schedule.
6. When you agree with a dry-run, push it yourself. In PowerShell, run
   `.\velair-schedule-sync.exe apply --yes`. For the Python download, run:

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

Source of truth for code is `sync.py` + `lib/`. Build the releases with:

```bash
make pack          # dist/velair-schedule-sync.py
make pack-windows  # dist/velair-schedule-sync.exe
```

The Windows build runs Windows Python and PyInstaller under Wine in an
x86-64 Linux container. The first build downloads the toolchain;
subsequent builds reuse cached layers. End users do not need Wine.

Docker Compose also runs the maintainer checks:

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
