# PLAN: NVDA Market Intelligence service (roll 20I-0830)

Initial plan, written and committed before any application code (2026-12-04 20:10 UTC).
The specification is the instructor README (`hammadmajeed/mlops_fall_26_open_lab`, commit `0bf671aa`).
Where my own working notes (`docs/MASTER_PROMPT.md`) disagree with it, the README wins (see `DECISIONS.md`).

## 1. Goal

A self-operating service that, for every OPEN replay event, fetches the authoritative NVDA snapshot,
verifies event identity, validates the data, checks drift, produces `probability_up` for the next session
(or a justified abstention), submits exactly one envelope before the deadline, and records local and
central evidence. It must run unattended for ~10 days on an always-on host, adapt to drift through an automatic
retrain + quality gate, and be monitored with Prometheus/Grafana/Alertmanager -> Slack.

## 2. Architecture

```
                         +--------------------- docker compose (name: nvda20i0830) --------------------+
 instructor API  <-----> | app (FastAPI :8000 + agent thread + training subprocess)                      |
 (replay only, HTTPS     |   - agent loop: FETCH > VALIDATE > DRIFT_CHECK > [RETRAIN_REQUESTED > TRAIN >  |
  polling, bearer)       |     QUALITY_CHECK > PROMOTE|REJECT] > PREDICT|ABSTAIN > SUBMIT                 |
                         |   - SQLite state (WAL) on volume `state`: events, decisions, receipts, outbox, |
                         |     clean bar history, drift state, model registry pointer                    |
                         |   - evidence JSONL + raw snapshots + model artifacts on volume `evidence`     |
                         | mlflow (tracking server, sqlite + artifacts on volume `mlflow`)              |
                         | prometheus (scrapes app, rules) -> alertmanager -> Slack (webhook from .env) |
                         | grafana (provisioned datasource + dashboard)                                 |
                         | mock-api (profile `mock`, development only: full instructor contract)        |
                         +------------------------------------------------------------------------------+
 data/ (DVC-tracked, mounted read-only at /data): nvda.csv (README DATASET_PATH), all_stocks_5yr.csv (auxiliary)
```

Modes: `DATA_MODE=offline` (CSV only, never calls the instructor API, starts with no credentials) and
`DATA_MODE=replay` (listener starts automatically; missing credentials are reported clearly). Same
`docker compose up --build -d`; only `.env` differs.

## 3. Milestones (in order)

| # | Milestone | Done when |
|---|---|---|
| M0 | Preflight | tools, auth, dataset facts checked (done) |
| M1 | Plan + ledger committed | this file, DECISIONS, REQUIREMENTS, .env.example, prompts.jsonl pushed |
| M2 | Data layer | loader, validator, canonical hash, snapshot store + tests |
| M3 | ML | features, leakage-safe walk-forward experiment, candidate comparison, shrinkage, artifact + registry, MLflow |
| M4 | Agent | listener state machine, idempotent submit, outbox, drift, retrain/gate/promote, metrics, API |
| M5 | Mock instructor server | full contract + scripted scenarios |
| M6 | Deployment | Dockerfile, compose, monitoring stack, alert to Slack, DVC remote, CI + GHCR |
| M7 | Verification | Layer 1 unit, Layer 2 compose-vs-mock e2e, Layer 3 fresh clone + audit + soak |
| M8 | Hosting + freeze | free always-on VM, preflight, access grants, challenge.md, tag, final SHA |

## 4. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Next-day direction is near-random, a model can be worse than the baseline | shrink toward the rolling base rate, choose shrinkage out-of-sample, keep a baseline-prior fallback |
| Replay price/volume basis differs from the dev CSV (unadjusted) | scale-free features only; never compute features across sources; drift reference taken from the API's own history |
| Malformed bars | strict validator; INVALID_DATA abstention only if the as_of bar is unusable; preserve raw snapshot |
| Duplicate or changed submissions after restart | persist envelope before POST; one decision per (session, roll, event) in SQLite; identical retries only |
| Retrain blocks polling | training runs in a separate process; polling/submission continue |
| Retrain storm in noisy periods | alert debounce on state transition, cooldown between retrains |
| 10-day uptime | restart policies, heartbeat healthcheck, log rotation, retention limits, free always-on VM, healthwatch |
| Secrets leak | `.env` git-ignored, webhook rendered to a file at runtime, secret scan in CI and before push |
| Laptop has 4 GB RAM / no `make` | slim images, `make` inside the app image and CI |

## 5. Test strategy (three layers)

1. Layer 1: `make test` (pytest + ruff) in the container and CI: validation, leakage, contract, idempotence,
   drift, retrain trigger, gate (promote and reject), fallback, endpoints, metrics, config.
2. Layer 2: real compose stack in replay mode against the mock server with scripted scenarios
   (malformed, repaired bars, shift, poisoned retrain, 429/503, restarts, FINISHED).
3. Layer 3: fresh clone acceptance, `scripts/audit.py` traceability, adversarial review, compressed 10-day soak.

## 6. Time plan (240 min lab)

0-15 preflight + plan; 15-60 data + ML; 60-130 agent, API, mock; 130-170 compose/monitoring/CI;
170-220 verification layers; 220-240 docs, exercise, freeze. Hosting and the soak can continue after the lab
until the freeze, since the replay date is announced later.

## 7. Evolution log

- 2026-12-04 20:10 UTC: Phase 0 done. Roll number confirmed by the user as `20I-0830` (README format); repo
  `nvda-20I-0830`, public. Docker Desktop 29.7 (4 CPU, 4 GB). No `make` on Windows and no winget, so `make` runs in
  the container/CI. Dataset matches the expected facts (619,040 rows, 505 tickers, NVDA 1,259 rows, 11 null opens,
  8 null highs/lows, no duplicates).
