# Velair heating sync via docker compose
# Bind-mount this tree so the container always runs local source.
# sudo make runs as root, which has no compose plugin, so `docker compose`
# is parsed by docker itself and -f fails. Fall back to the standalone v2 binary.
ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
COMPOSE_BIN := $(shell docker compose version >/dev/null 2>&1 && echo docker compose || echo /usr/local/bin/docker-compose)
COMPOSE := $(COMPOSE_BIN) -f $(ROOT)/compose.yaml --project-directory $(ROOT)
COMPOSE_HA := $(COMPOSE) -f $(ROOT)/compose.ha.yaml --profile ha
COMPOSE_WIN := $(COMPOSE_BIN) -f $(ROOT)/compose.windows.yaml --project-directory $(ROOT)
RUN := $(COMPOSE) run --rm --volume $(ROOT):/app velair
PYTEST := $(COMPOSE) run --rm --volume $(ROOT):/app --entrypoint python velair -m pytest
ARGS ?=

.PHONY: help build pack pack-windows validate show compare test backup restore apply apply-yes collect thermal forecast fixtures check ha-up ha-down test-ha

help: ## list targets
	@grep -E '^[a-zA-Z0-9_-]+:.*?##' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  %-12s %s\n", $$1, $$2}'

build: ## build image
	$(COMPOSE) build

pack: ## build platform-neutral zipapp dist/velair-schedule-sync.py
	$(COMPOSE) run --rm --volume $(ROOT):/app --entrypoint python velair scripts/pack.py

pack-windows: ## build standalone Windows x64 executable
	$(COMPOSE_WIN) run --rm --build -T windows

validate: ## lint schedule offline
	$(RUN) validate $(ARGS)

show: ## show resolved schedule (ARGS=--entity climate.hc1 --day weekday)
	$(RUN) show $(ARGS)

compare: ## schedule vs history (ARGS=--entity climate.hc2 --day sat --date YYYY-MM-DD)
	$(RUN) compare $(ARGS)

test: ## check HA connection
	$(RUN) test $(ARGS)

backup: ## backup live schedules
	$(RUN) backup $(ARGS)

restore: ## restore backup (ARGS=backups/<file>.yaml)
	$(RUN) restore $(ARGS)

apply: ## dry-run apply
	$(RUN) apply --dry-run $(ARGS)

apply-yes: ## apply schedules to HA
	$(RUN) apply --yes $(ARGS)

collect: ## pull stats into reviews (ARGS=--since YYYY-MM-DD)
	$(RUN) collect $(ARGS)

thermal: ## fit UA/tau (ARGS=--since YYYY-MM-DD [--until YYYY-MM-DD] [--dry-run])
	$(RUN) thermal $(ARGS)

forecast: ## read-only forecast/outdoor decision check (ARGS=[--bias-days N])
	$(RUN) forecast-check $(ARGS)

fixtures: ## run bad-fixture linter checks
	$(COMPOSE) run --rm --volume $(ROOT):/app --entrypoint python velair tests/run_bad_fixtures.py

check: ## offline pytest + fake HA blackbox
	$(PYTEST) -q $(ARGS)

ha-up: ## start optional local HA on 127.0.0.1:8123
	@mkdir -p $(ROOT)/tests/ha/config
	@test -f $(ROOT)/tests/ha/config/configuration.yaml || \
		cp $(ROOT)/tests/ha/configuration.yaml $(ROOT)/tests/ha/config/configuration.yaml
	$(COMPOSE_HA) up -d homeassistant

ha-down: ## stop optional local HA
	$(COMPOSE_HA) down

test-ha: ## smoke test against local HA only (tests/ha.env)
	$(COMPOSE) run --rm --volume $(ROOT):/app --entrypoint python velair tests/run_ha_smoke.py
