CONFIG ?= baseline
CONCURRENCY ?= 4
export CONFIG
dc = docker compose
run = $(dc) exec -T -e CONFIG=$(CONFIG) agent python

.PHONY: env weights up health seed test release-check eval load down clean

env:
	@test -f .env || python3 -c 'import secrets; print("\n".join(k+"="+secrets.token_hex(20) for k in ["PG_PASSWORD","ALICE_TOKEN","ANTON_TOKEN","BORIS_TOKEN","OLGA_TOKEN"]))' > .env

weights:
	bash tools/download.sh

up: env weights
	$(dc) up -d --build --wait

health:
	$(run) -m app.smoke health

seed:
	$(run) tools/validate_data.py
	$(run) -m app.ingest

test release-check:
	$(run) -m tests.bench test

eval:
	$(run) -m tests.bench eval

load:
	$(run) -m tests.bench load $(CONCURRENCY)

down:
	$(dc) down

clean:
	$(dc) down -v

.PHONY: rollback rebuild-memory
rollback:
	$(dc) exec -T -e CONFIG=baseline agent python -m tests.bench rollback

rebuild-memory:
	$(run) -c 'from app.ingest import rebuild; rebuild()'

.PHONY: summary
summary:
	$(run) tools/summary.py
	$(run) tools/traces.py
