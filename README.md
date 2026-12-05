# NVDA Market Intelligence: self-operating next-day direction service

Roll number `20I-0830` · repository `salarshoaib/nvda-20I-0830` · image `ghcr.io/salarshoaib/nvda-20i-0830`

The service estimates `P(close of next NVDA session > today's close)` from completed daily bars, submits one
auditable decision per instructor replay event, detects drift, retrains itself, gates and promotes models, and
reports everything to Prometheus/Grafana/Alertmanager (Slack), MLflow and JSON Lines evidence.
It is a simulated research service: **not investment advice, no trading, no guarantee of returns.**

## Quick start

```bash
cp .env.example .env            # offline mode works with no credentials
docker compose up --build -d    # same command for offline and replay; only .env differs
curl localhost:8000/health      # {"status":"ok","roll_no":"20I-0830"}
curl localhost:8000/ready       # 200 once the model is trained/loaded (about 30 s on first boot)
docker compose exec app make test    # lint + 60 tests inside the deployment
docker compose exec app make train   # train on the data visible to this deployment (through the gate)
```

UIs: API `:8000`, MLflow `:5000`, Prometheus `:9090`, Alertmanager `:9093`, Grafana `:3000` (dashboard
"NVDA agent operations", admin password from `GRAFANA_ADMIN_PASSWORD`).

Data: `data/nvda.csv` is DVC-tracked. `dvc pull` restores it from the remote committed in `dvc_remote/`; if you
skip that step the app reads the identical bytes from that packaged cache (content-addressed by the md5 in
`data/nvda.csv.dvc`), so a fresh clone boots without extra steps.

## Modes

| `DATA_MODE` | Behaviour |
|---|---|
| `offline` | Uses `DATASET_PATH` only, never creates an instructor API client, starts without credentials. Trains the initial model on first boot, serves the API and metrics. |
| `replay` | The listener starts automatically with the container and polls `GET /v1/session` with the bearer token. Missing `MARKET_API_URL`, `MARKET_API_TOKEN`, `SESSION_ID` or `ROLL_NO` is reported clearly: the log says `CONFIGURATION ERROR: ...`, `/health` stays 200 and `/ready` returns 503 with the message (no crash loop). |

`.env` keys (see `.env.example`): `ROLL_NO, DATA_MODE, DATASET_PATH, MARKET_API_URL, MARKET_API_TOKEN, SESSION_ID,
POLL_SECONDS, BARS_LIMIT, EVIDENCE_PATH, SLACK_WEBHOOK_URL`, plus `STATE_PATH, MLFLOW_TRACKING_URI,
GRAFANA_ADMIN_PASSWORD` and optional offline-only policy overrides. Drift and gate criteria are frozen in
`src/nvda_agent/policy.py`; replay mode ignores overrides.

## Architecture

```
 instructor API (replay)  <-- HTTPS polling, bearer -->  app :8000
                                                          ├─ FastAPI: /health /ready /prediction/latest /metrics /agent/status
                                                          ├─ agent loop (thread): FETCH → VALIDATE → DRIFT_CHECK → PREDICT/ABSTAIN → SUBMIT
                                                          │     └─ drift alert → RETRAIN_REQUESTED → TRAIN (separate process)
                                                          │           → QUALITY_CHECK → PROMOTE | REJECT (atomic registry swap)
                                                          ├─ evidence outbox (thread) → POST /v1/agent-events until evidence cutoff
                                                          ├─ SQLite WAL state (volume `state`): decisions, receipts, outbox, bars, drift state
                                                          └─ JSONL evidence + raw snapshots + manifests (volume `evidence`)
 mlflow :5000 (volume `mlflow`)   prometheus :9090 → alertmanager :9093 → Slack   grafana :3000
```

Source map: `config.py` (env), `policy.py` (frozen criteria), `data.py` (validation, canonical hash),
`features.py` (scale-free features, labels), `training.py` / `trainer.py` (walk-forward, fitting, retrain job,
MLflow), `drift.py`, `gate.py`, `registry.py` (versioned artifacts, last-known-good and baseline fallbacks),
`store.py` (SQLite), `client.py` (instructor API), `agent.py` (decision policy), `api.py`, `metrics.py`.
`mock_server/` is the development mock of the instructor contract.

## Endpoints

| Endpoint | Response |
|---|---|
| `GET /health` | 200 `{"status":"ok","roll_no":"20I-0830"}` while the process is alive |
| `GET /ready` | 200 `{"ready":true,"model_version":...}` when a model is loaded, state is available and the agent heartbeat is fresh; otherwise 503 with `error` |
| `GET /prediction/latest` | last attempted envelope (exact payload), 404 before the first attempt |
| `GET /metrics` | Prometheus text: `nvda_predictions_total{status}`, `nvda_data_validation_failures_total`, `nvda_drift_detected`, `nvda_model_retrains_total{outcome}`, `nvda_prediction_latency_seconds`, `nvda_submission_failures_total`, plus heartbeat, outbox depth, rolling Brier, drift statistics, model info, agent state |
| `GET /agent/status` | `{roll_no,last_event_id,state,last_action,model_version,drift_detected,last_receipt_id}` |

**Agent states:** `STARTING` (loading/training model), `CONFIG_ERROR`, `OFFLINE_READY`, `WAITING` (session not
started; warm-up snapshot stored), `PROCESSING` (handling an OPEN event), `SUBMITTED` (receipt stored),
`CLOSED`, `FINISHED` (labels settled, evidence still delivered), `BACKOFF` (transient API failure).
**Actions:** the README enum `FETCH, VALIDATE, DRIFT_CHECK, RETRAIN_REQUESTED, TRAIN, QUALITY_CHECK, PROMOTE,
REJECT, PREDICT, SUBMIT, ABSTAIN, ERROR`.

## How a replay event is handled

1. Poll `/v1/session` at the advertised `poll_seconds`. A repeated poll of an event that already has a decision does
   nothing (or retries the identical pending payload).
2. `GET /v1/bars?limit=BARS_LIMIT`; `session_id`, `event_id` and `as_of` must match the session response, else the
   response is discarded and the agent re-polls. The raw body is archived byte-for-byte in `evidence/snapshots/`.
3. Validate every bar (README field table). Valid rows update the clean history; dates whose latest version is
   invalid are removed (the latest snapshot is authoritative, a later repair restores them).
4. Settle matured labels, then compute data drift and performance drift. A new actionable alert queues a retrain.
5. Decide: invalid/missing `as_of` bar → `ABSTAINED/INVALID_DATA`; otherwise always `PREDICTED` (model, or the
   base-rate predictor when the model cannot be used). No abstention for ordinary uncertainty.
6. Persist the envelope, then POST it. 201/200 + receipt = accepted; 429/503/timeouts retry the same envelope
   before `deadline_utc` (server time from the `Date` header; `Retry-After` honoured); 401/403/409/422 are logged
   and not retried blindly.
7. Evidence (`DRIFT_CHECK` for every event, validation failures, retrain/gate/promotion/rejection) goes through a
   persistent outbox to `/v1/agent-events`, asynchronously, until `evidence_deadline_utc`.

## Model and evaluation (details and alternatives in DECISIONS.md)

Logistic regression (C=0.01) on 25 scale-free features, shrunk toward the causal base rate:
`p = base + 0.25 (p_model − base)`, clipped to [0.05, 0.95]. Chosen by expanding-window walk-forward evaluation
(quarterly folds, training rows strictly before each fold by target date), selection on 2015-07..2017-01 and an
untouched holdout 2017-02..2018-02 (`evidence/ml/walkforward.json`). Holdout (256 days): Brier 0.2499 vs baseline
0.2513 (skill +0.56%), accuracy 0.574, balanced accuracy 0.516. The edge is small and not statistically strong;
the design goal is to never be much worse than the baseline.

## Replay runbook

Pre-replay (host): always-on machine or VM, no sleep, stable outbound internet (no inbound port needed), Docker
enabled at boot, at least 5 GB free disk.

1. `git checkout final` (frozen source), `cp .env.example .env`.
2. Fill in the instructor values: `DATA_MODE=replay`, `MARKET_API_URL` (base URL, no `/v1`), `MARKET_API_TOKEN`,
   `SESSION_ID`, and `SLACK_WEBHOOK_URL`.
3. `sh scripts/preflight.sh` (validates `.env`, one `GET /v1/session`, disk, service health; never submits).
4. `docker compose up --build -d`, then `docker compose ps` and `curl localhost:8000/agent/status`.
5. Leave it running. `scripts/healthwatch.sh` (cron every 5 min) posts to Slack if the agent stalls.

Post-replay: wait until after `evidence_deadline_utc`, then `sh scripts/export_evidence.sh`, check
`docker compose logs app | tail`, and commit nothing new to source (freeze). `docker compose down` keeps the
named volumes.

## Testing

`make test` = ruff + pytest (62 tests, also run inside the image by CI with no mounts): validation of every invalid case, leakage (features never use future rows,
labels/ties, walk-forward cutoffs, scaler fit on train only, no feature across a source seam), contract (exact
keys, direction rule, abstention envelope, canonical hash), idempotence and restarts, retries with identical
payloads, drift (fires/silent/min-sample/scale invariance), the drift → retrain → gate path end to end with both
**promotion** (the new model serves the next event) and **rejection** (poisoned candidate, incumbent keeps serving),
fallback on a corrupt model, endpoints and metric names, config validation, Retry-After never undercut.

Three verification layers (results in `evidence/verification/`):
1. Layer 1: unit/integration tests (`layer1_pytest.txt`, `pytest_junit.xml`, `make_test_in_container.txt`).
2. Layer 2: `scripts/e2e_compose.py` drives the real Compose stack against the mock API: malformed bars, 429/503,
   event mismatch, restart mid-event, volatility shift -> drift -> retrain -> quality gate -> decision, FINISHED.
   Run 47496118462: 28/28 passed; the gate rejected the candidate (`beats_incumbent` failed) and the incumbent
   kept serving (`layer2.json`, `../runtime_ci/agent_events.jsonl`).
3. Layer 3: fresh-checkout offline boot, `make train` in the container, Grafana/Prometheus/MLflow checks
   (`layer3_offline_boot.txt`, `make_train.txt`), a compressed soak (200 events, 18 restarts, 61 faults: 0 missed,
   0 duplicates, `soak.json`), an independent adversarial review (DECISIONS.md D11), and `scripts/audit.py`
   (`traceability.md`: 66 verified, 0 failed, 3 blocked on user inputs).

## Limitations

- Next-day direction is close to random; measured skill is small and may be zero or negative in a new regime.
- The replay price/volume basis may differ from the development CSV; features are scale-free and computed per
  source, but an undocumented basis change inside the replay would look like a price jump.
- Drift tests on 30 bars have limited power for mean shifts (about 9% detection for +0.6%/day); volatility and
  volume shifts are detected far more reliably (83% and 74% in calibration).
- Retraining needs at least 5 fresh labeled replay rows (newer than the serving model's cutoff) as the gate
  holdout; earlier alerts are recorded as blocked and retried automatically. A 5 to 30 row holdout has little
  statistical power, so the gate favours the incumbent (DECISIONS.md D11).
- A 30-bar drift window needs roughly 15+ post-shift bars to fire, and performance drift needs 20 matured labels,
  so in a 10-day replay a late shift may go undetected. The thresholds were calibrated on history and not
  loosened at the last minute.
- Kubernetes (bonus): `k8s/` runs on Minikube (verified in CI, `evidence/k8s/`); only the read-only API scales,
  the writer stays a single replica. The 10-day replay deployment is Docker Compose on one host (`deploy/`).
- No guarantee of returns; this is a forecasting exercise, not investment advice.
- Data availability depends on the instructor API; during outages the agent backs off and cannot submit.
