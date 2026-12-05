# Works inside the app container (docker compose exec app make test|train) and on any host with Python + make.
PY ?= python

.PHONY: test lint train experiment drift-calibration up down alert-test export-evidence audit e2e

test: lint
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check src tests mock_server scripts

# offline: trains on DATASET_PATH; replay: on currently visible replay data + CSV, through the quality gate
train:
	$(PY) -m nvda_agent.train_cli

experiment:
	$(PY) scripts/experiment.py data/nvda.csv evidence/ml/walkforward.json

drift-calibration:
	$(PY) scripts/drift_calibration.py

up:
	docker compose up --build -d

down:
	docker compose down

alert-test:
	sh scripts/alert_test.sh

export-evidence:
	sh scripts/export_evidence.sh

audit:
	$(PY) scripts/audit.py

e2e:
	$(PY) scripts/e2e_compose.py
