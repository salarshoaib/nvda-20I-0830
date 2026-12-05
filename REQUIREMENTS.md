# Requirements ledger

Every mandatory statement in the instructor README, one row each. Status: TODO, DONE (implemented), VERIFIED (a
check ran and passed; the evidence path shows it), BLOCKED (needs something only the user/instructor can supply,
see BLOCKERS.md). Statuses below are taken from the audit of e2e run 47496118462 (66 verified, 0 failed, 3 blocked), then R55 (real Slack delivery) and R69 (Minikube run 47498206981) were verified afterwards; R61 stays blocked on the exercise text. `scripts/audit.py` re-checks each row and writes
`evidence/verification/traceability.md`.

| ID | Requirement (README) | Implementation | Verification | Status | Evidence |
|---|---|---|---|---|---|
| R01 | Initial plan in Git history; plan evolution retained | PLAN.md | first commit contains PLAN.md | VERIFIED | git log |
| R02 | Meaningful incremental commits, traceable changes, reproducible final commit | git history | `git log --oneline` | VERIFIED | git log |
| R03 | Genuine supervised model with probability output, past-only evaluation | src/nvda_agent/model.py, train.py | tests/test_leakage.py, evidence/ml/ | VERIFIED | evidence/ml/ |
| R04 | Justify model selection with out-of-sample evaluation | DECISIONS.md, evidence/ml/walkforward.json | train.py output | VERIFIED | evidence/ml/ |
| R05 | DVC: initial snapshot and changed snapshot versioned, hashes recorded, retrieval reproducible | data/*.dvc, .dvc/, dvc_remote/ | fresh-clone `dvc pull` | VERIFIED | evidence/dvc/ |
| R06 | MLflow: initial and subsequent runs with params, metrics, data version, artifacts; deployed model + promotion record | train.py, agent retrain, mlflow service | evidence/mlflow/ export | VERIFIED | evidence/mlflow/ |
| R07 | GET /health -> 200 {status:"ok", roll_no} | api.py | tests/test_api.py | VERIFIED | |
| R08 | GET /ready -> 200 when model and deps ready else 503; {ready, model_version} | api.py | tests/test_api.py | VERIFIED | |
| R09 | GET /prediction/latest -> last attempted envelope or 404; no secrets | api.py | tests/test_api.py | VERIFIED | |
| R10 | GET /metrics Prometheus text with required metric names | metrics.py | tests/test_metrics.py | VERIFIED | |
| R11 | GET /agent/status {roll_no,last_event_id,state,last_action,model_version,drift_detected,last_receipt_id}; states documented | api.py, README | tests/test_api.py | VERIFIED | |
| R12 | Metrics: nvda_predictions_total{status}, nvda_data_validation_failures_total, nvda_drift_detected, nvda_model_retrains_total{outcome}, nvda_prediction_latency_seconds, nvda_submission_failures_total; useful before first event | metrics.py | tests/test_metrics.py | VERIFIED | |
| R13 | Offline mode uses CSV only, never contacts instructor API, starts without credentials | config.py, main.py | tests/test_config.py | VERIFIED | |
| R14 | Replay mode starts listener automatically on start; rejects missing credentials clearly | config.py, agent.py | tests/test_config.py, Layer 2 | VERIFIED | |
| R15 | Same `docker compose up --build -d` for both modes; configuration-only switch | compose.yaml | Layer 2/3 | VERIFIED | |
| R16 | .env.example with all README keys; .env private and git-ignored | .env.example, .gitignore | audit | VERIFIED | |
| R17 | Configurable poll and drift settings; no hardcoded dates, credentials, roll number | config.py | audit grep | VERIFIED | |
| R18 | Runtime settings cannot override frozen decision criteria during replay | policy.py, config.py | tests/test_config.py | VERIFIED | |
| R19 | Poll GET /v1/session with bearer token at advertised interval; ignore unknown keys | client.py, agent.py | tests/test_agent.py | VERIFIED | |
| R20 | WAITING: no prediction; optional warm-up bars; load offline model | agent.py | tests/test_agent.py | VERIFIED | |
| R21 | OPEN: fetch bars, verify session_id/event_id/as_of match; mismatch -> discard and re-poll | agent.py | tests/test_agent.py | VERIFIED | |
| R22 | Validate data; reject unsafe data rather than fabricate | data.py | tests/test_validation.py | VERIFIED | |
| R23 | Check drift for every OPEN event | agent.py, drift.py | tests/test_agent.py | VERIFIED | |
| R24 | Submit before deadline; exactly one accepted decision per (session, roll, event); repeated poll is not a new day | agent.py, store.py | tests/test_idempotence.py | VERIFIED | |
| R25 | Persist envelope before sending; attach receipt; preserve receipt and payload across restarts | store.py | tests/test_idempotence.py, Layer 2 restart | VERIFIED | |
| R26 | CLOSED: no new submission; identical retry may recover receipt | agent.py | tests/test_agent.py | VERIFIED | |
| R27 | FINISHED: no forecast; settle delayed labels with final bar; flush logs; stop prediction polling; continue evidence until cutoff | agent.py | tests/test_agent.py | VERIFIED | |
| R28 | Next trading date from server; never +1 calendar day | agent.py | tests/test_contract.py | VERIFIED | |
| R29 | Payload fields exactly per contract (schema_version..reason_code) | contract.py | tests/test_contract.py | VERIFIED | |
| R30 | direction = UP iff probability_up > 0.5; probability finite in [0,1] | contract.py | tests/test_contract.py | VERIFIED | |
| R31 | Labels: UP iff next valid close > current close; ties DOWN; final row unlabeled | features.py | tests/test_leakage.py | VERIFIED | |
| R32 | trained_through = latest date of any observation used in fitting incl. labels, <= as_of | model.py, agent.py | tests/test_leakage.py | VERIFIED | |
| R33 | model_sha256 = SHA-256 of serialized model file; data_sha256 = canonical bars JSON (reference json.dumps) | contract.py | tests/test_contract.py | VERIFIED | |
| R34 | model_version identifies artifact and is stable until new promotion | registry.py | tests/test_gate.py | VERIFIED | |
| R35 | Abstention envelope: ABSTAINED, direction null, probability null, reason in enum; drift_detected boolean; data_sha256 null only for INVALID_DATA serialization failure | contract.py | tests/test_contract.py | VERIFIED | |
| R36 | No abstention for ordinary uncertainty | agent.py | tests/test_agent.py | VERIFIED | |
| R37 | HTTP handling: 201/200 success; 401/403 config error; 422 contract; 409 conflict; 429/503/timeouts retry same envelope within deadline honoring Retry-After; never accepted without receipt; never send MISSED | client.py, agent.py | tests/test_submit.py | VERIFIED | |
| R38 | predictions.jsonl with required fields, one record per attempted request, no tokens | evidence.py | tests/test_evidence.py | VERIFIED | |
| R39 | agent_events.jsonl with required fields and action enum | evidence.py | tests/test_evidence.py | VERIFIED | |
| R40 | Archive raw snapshot (byte-for-byte), model artifact and provenance | agent.py, registry.py | Layer 2 | VERIFIED | |
| R41 | POST /v1/agent-events exact v2 envelope, <=64 KiB, unique evidence_id <=128; DRIFT_CHECK per event plus validation failures, alerts, retrain, quality, promotion/rejection with real values | outbox.py | tests/test_outbox.py, Layer 2 | VERIFIED | |
| R42 | Evidence delivery asynchronous, never delays predictions, retried until evidence cutoff; agent_receipts.jsonl | outbox.py | tests/test_outbox.py | VERIFIED | |
| R43 | Detect data drift and performance drift with own justified method, thresholds, sample requirements | drift.py, DECISIONS.md | tests/test_drift.py | VERIFIED | |
| R44 | Malformed data is a data-quality event, not drift | agent.py | tests/test_agent.py | VERIFIED | |
| R45 | Update performance statistics only when labels mature | agent.py | tests/test_agent.py | VERIFIED | |
| R46 | Every new actionable drift alert automatically starts retraining | agent.py | tests/test_retrain.py | VERIFIED | |
| R47 | Insufficient safe labeled data -> record blocked attempt, resume automatically | agent.py | tests/test_retrain.py | VERIFIED | |
| R48 | Fixed measurable quality gate; passing candidate becomes actual serving model; failing one does not | gate.py, registry.py | tests/test_gate.py (both outcomes) | VERIFIED | |
| R49 | Record trigger, training outcome, quality decision, deployment/rejection; provenance and fallback preserved | agent.py, registry.py | Layer 2 | VERIFIED | |
| R50 | Keep servicing events within deadlines (poll during training) | agent.py, trainer subprocess | Layer 2 | VERIFIED | |
| R51 | Compose: app + supporting services, persistent state, networking, env config; `docker compose down` keeps named volumes | compose.yaml | Layer 3 | VERIFIED | |
| R52 | make test and make train work inside the deployment (CSV in dev, visible data in replay) | Makefile | Layer 3 | VERIFIED | |
| R53 | GitHub Actions: tests + image build on push; versioned image to GHCR on main/release; no registry secrets | .github/workflows/ci.yml | gh run | VERIFIED | |
| R54 | Prometheus scrapes real metrics; Grafana dashboard with data quality, drift, submissions, latency, model lifecycle | monitoring/ | Layer 2 queries | VERIFIED | |
| R55 | Alert rule on data quality or drift; real Alertmanager -> Slack delivery; redacted evidence | monitoring/alertmanager, scripts/alert_test.sh | evidence/alerts/ | VERIFIED (delivery) | evidence/alerts/alert_test_20261205T081732Z.json (real Slack, 1 sent, 0 failed); rules + routing in evidence/verification/alert_rules.txt, alert_routing.txt (CI, fake receiver) |
| R56 | Tests for data quality, leakage, contract, duplicates, promotion/fallback; pass on fresh build | tests/ | make test, CI | VERIFIED | |
| R57 | No secrets in Git, traces, dashboards | .gitignore, secret scan | CI gitleaks | VERIFIED | |
| R58 | No external market data during replay; no central calls in dev | client.py | tests/test_config.py | VERIFIED | |
| R59 | README: start, test, train, architecture, limitations (uncertainty, data availability, drift, no guarantee of returns) | README.md | audit | VERIFIED | |
| R60 | DECISIONS.md: alternatives, risks, debugging, policy rationale | DECISIONS.md | audit | VERIFIED | |
| R61 | challenge.md with the individualized exercise and evidence | challenge.md | audit | BLOCKED | |
| R62 | submission.json keys: challenge_path, roll_no, repo_url, plan_path, compose_path, test_command, train_command, evidence_path, prompt_log_path, model_manifest_path, ci_workflow_path | submission.json | audit | VERIFIED | |
| R63 | Model manifest: path/version/hash, training cutoff, dataset hash/DVC revision, MLflow run ID, validation metrics | evidence/model_manifest.json | audit | VERIFIED | |
| R64 | prompts.jsonl with keys id,timestamp_utc,tool,task,prompt,response,parent_id,decision,verification,evidence_ref; reflection | prompts.jsonl | audit | VERIFIED | |
| R65 | Repository named nvda-<ROLL_NO>, instructor has read access | GitHub | gh api | VERIFIED | |
| R66 | Report raw accuracy, balanced accuracy, coverage and Brier score | evidence/ml/, agent metrics | audit | VERIFIED | |
| R67 | Required layout: README, PLAN, DECISIONS, compose, .env.example, Dockerfile, workflows, DVC, src, tests, challenge, monitoring, evidence, prompts, submission | repo | audit | VERIFIED | |
| R68 | Use no GPU / paid LLM keys; CPU-friendly | requirements | audit | VERIFIED | |
| R69 | Kubernetes with probes and scaling (bonus) | k8s/ | evidence/k8s/ | VERIFIED (bonus; Minikube run 47498206981) | |
