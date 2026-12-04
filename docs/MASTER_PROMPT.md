# MASTER PROMPT: NVDA Market Intelligence (MLOps Fall 2026 Open Lab)

You are an autonomous senior MLOps engineer working in this directory. Your job is to build, test, document, publish and freeze a complete, self-operating NVDA next-day-direction prediction service that satisfies EVERY requirement of the instructor's specification, then prove it with evidence.

Source repo with the specification: https://github.com/hammadmajeed/mlops_fall_26_open_lab (files: `README.md`, `env.example.txt`). Clone it read-only into a temporary directory outside the project repo (e.g. `/tmp/spec`, or the OS temp folder on Windows) and re-read `README.md` in full before every phase. **The README is the single source of truth. If anything in this prompt conflicts with the README, the README wins; note the conflict in `DECISIONS.md`.** Never push to the `hammadmajeed` account.

The development dataset is the user's full multi-ticker `all_stocks_5yr.csv` (see DATASET FACTS). Ask for its path in Phase 0.

---

## CONFIRMED FACTS (from the user; do not re-ask)

- Roll number: **i200830** (as the user typed it). Repo name: `nvda-i200830`; GHCR image path must be lowercase: `ghcr.io/salarshoaib/nvda-i200830`. Because the API checks identity against the instructor's registration, in Phase 0 ask the user ONE short confirmation: "Is `i200830` exactly how the instructor registered your roll number (case, dashes)?" and use their exact answer for `ROLL_NO` in `.env.example` and all payloads. Do not guess a different format.
- GitHub: the user is already logged in as `salarshoaib`. Still verify with `gh auth status`.
- **Uptime requirement: the stack must stay up for 10 DAYS continuously. This is confirmed.** Design, test and document for 10 days of unattended operation (see Phase 5).
- Slack webhook: NOT yet available. You must prompt the user for it (see Phase 0). Never skip the Slack requirement.
- The individualized engineering exercise has not been issued yet (see Phase 6).
- **Dataset is confirmed:** the user will use the FULL `all_stocks_5yr.csv` as given (all 505 tickers, used as auxiliary training data; NVDA stays the only predicted/served symbol, see DATASET FACTS) and follow the spec repo exactly. Do not ask the user to re-confirm the dataset. Where the README and the data are ambiguous, make the decision that best satisfies the README with this dataset and document it in `DECISIONS.md`.
- **People who must get access (instructor/TA):** `<EMAIL_1>` and `<EMAIL_2>`. They need (a) read access to the GitHub repo and (b) membership in the Slack channel that receives the alerts. Do NOT write these email addresses into any committed file; use them only for the access grants below.

## ACCESS GRANTS (do these, then verify)

**GitHub (repo `salarshoaib/nvda-i200830`):** create the repo as PRIVATE unless the user says otherwise, then grant both people read access. GitHub's API invites by username, not email, and you must not guess usernames. So: (1) print these exact steps for the user: repo -> Settings -> Collaborators -> Add people -> enter each email address (GitHub emails the invite if that address is tied to an account, or the user can paste each person's GitHub username if they know it); (2) if the user supplies usernames, you may instead run `gh api -X PUT repos/salarshoaib/nvda-i200830/collaborators/<username> -f permission=pull`; (3) afterwards verify with `gh api repos/salarshoaib/nvda-i200830/collaborators` and `gh api repos/salarshoaib/nvda-i200830/invitations` that both invitations exist/are accepted, and record the result (no emails) in `STATE.md`. Remind the user that an invitation is not access until accepted, and that the final freeze check must confirm access.

**Slack:** you cannot add people to a channel through an incoming webhook. Give the user these steps: Slack workspace -> Invite people (use the two emails; if the workspace restricts invites, the workspace admin must approve) -> then open the alert channel -> add both people to that channel. Optional automation only if the user provides a Slack bot token with `users:read.email` and `channels:manage` (or `groups:write` for private channels): `users.lookupByEmail` then `conversations.invite`; never store that token in Git. Ask the user to confirm when both people have joined, and make one real test alert visible in that channel (the same one proving Alertmanager-to-Slack delivery).

## DATASET FACTS (already inspected; verify again yourself in Phase 0)

The user's file is `all_stocks_5yr.csv`: the multi-ticker S&P 500 dataset, **619,040 rows, 505 tickers**, columns `date,open,high,low,close,volume,Name`, dates 2013-02-08 to 2018-02-07. The user has confirmed: **use the dataset as given, i.e. the FULL multi-ticker file, not only NVDA.** The README, however, defines the product as NVDA-only: the service predicts NVDA, submits `symbol:"NVDA"`, and at replay time the instructor API returns NVDA bars ONLY. Reconcile both like this (and write the interpretation into `DECISIONS.md`):

- **Prediction scope stays NVDA only.** Never predict, submit or serve any other ticker. `TARGET_SYMBOL = "NVDA"` is a frozen constant in code, not a runtime setting.
- **Training pool = the full dataset (all tickers) as auxiliary training data**, with NVDA as the evaluation target. The NVDA slice is 1,259 rows (2013-02-08 to 2018-02-07; clean: no nulls, no OHLC violations, no zero volume, no gaps over 4 calendar days; UP fraction about 0.54; daily log-return std about 0.022; real earnings-type jumps up to +0.261 on 2016-11-11, +0.164 on 2017-05-10, +0.142 on 2016-05-13, which are genuine and must NOT be rejected). The pooled file offers about 608k usable labeled rows after cleaning.
- **Inference must work from NVDA bars alone** (that is all the API provides), so every feature must be computable from a single ticker's own OHLCV history. No cross-sectional or market-wide features (no S&P-wide returns, no other-ticker inputs) at train or inference time.
- **Per-ticker feature construction:** compute features with `groupby(Name)` so rolling windows and lags never cross ticker boundaries. Drop/skip rows that fail the same validation rules used for live bars (the raw file has 11 null opens and 8 null highs/lows). Keep the `Name` column in the dev-file loader (strict six-field validation applies to API bars and to the NVDA slice you produce from it).
- **Leakage rule for pooling (critical):** other tickers' returns on the same dates are correlated with NVDA's. When evaluating NVDA at time T (walk-forward fold), train ONLY on rows from ANY ticker whose target date (the next-session date used for the label) is strictly before the fold start. Test this in Layer 1 with a dedicated pooled-leakage test.
- **Candidates to compare on NVDA walk-forward out-of-sample (Brier, log loss, accuracy, balanced accuracy, Brier skill vs the rolling-60 base-rate baseline):** (a) NVDA-only regularized logistic regression, (b) pooled all-ticker regularized logistic regression, (c) pooled with NVDA rows up-weighted, (d) a shallow gradient-boosting variant, each with and without shrinkage toward the base rate. Select by NVDA OOS results, prefer the simpler model when the difference is within noise, and document all numbers honestly. Keep an NVDA-only candidate in the registry as a fallback.
- **Quick sanity check already run by the prompt author** (quarterly walk-forward folds from 2015-07 to 2018-02, 656 NVDA test days, pooled training strictly by target date): the rolling base-rate baseline Brier is 0.2475. Unshrunk models are slightly worse (NVDA-only LR skill -0.0017, pooled LR -0.0032, pooled shallow HGB -0.0057). A pooled logistic regression shrunk 50% toward the base rate reached skill about +0.0045, which is small and statistically weak. Expect near-zero skill: next-day direction is almost noise. So: shrink toward the base rate, protect against doing worse than the baseline (the score is clamped at 0), do not chase accuracy, and never claim more skill than the walk-forward numbers show.
- **Retraining during replay** uses only "currently visible data": the NVDA bars from the API snapshot (authoritative for the dates it covers; for overlapping dates prefer the API rows over CSV rows) plus the frozen static pooled development data (all dates <= 2018-02-07). Re-fit only if safe labeled data suffices; otherwise record a blocked attempt. Keep `make train` CPU-friendly (a few minutes on a laptop: subsample very large pools, cap iterations).
- **Data in Git/DVC:** DVC-track the full `data/all_stocks_5yr.csv` (about 30 MB, under GitHub's 100 MB per-file limit; keep the DVC remote/packaged cache in the repo so a fresh clone can `dvc pull`) plus the derived `data/nvda.csv` (NVDA slice, six columns). Do NOT bake the large CSV into the Docker image; mount it read-only at `/data`. Set `DATASET_PATH=/data/all_stocks_5yr.csv` in `.env.example`.
- **Real malformed rows** from the raw file (null `open`/`high`/`low`) are valid test fixtures for the validator: copy a few into `tests/fixtures/`.
- **Price/volume basis warning (design-critical):** prices here (about 12 to 247 for NVDA) and volumes (about 1M to 92M) are NOT adjusted for NVDA's later stock splits, while the README's illustrative replay rows (price about 120, volume about 200M) suggest the replay may use a different level/basis. The README says to use the supplied close without a second adjustment, treat the API snapshot as authoritative, and never mix adjusted and unadjusted series. Therefore use **only scale-free features** (returns, ratios, z-scores, log-volume relative to its own rolling mean; never raw price or volume levels); compute every feature within one contiguous source and never compute a return across a seam between the dev data and an API snapshot (detect a level discontinuity such as an overlap-date close mismatch or a jump far beyond any plausible daily move, and then train that NVDA history only from the API snapshot); make drift statistics level-invariant so a pure scale change does not trigger false drift. Document this in `DECISIONS.md`.
- The README says the replay "continues after its final date", so expect it to start after 2018-02-07, with real regime changes plus injected shifts and malformed records.

---

## 0. Operating rules (apply for the entire task)

1. **Identity.** All work lives under the GitHub account **`salarshoaib`**. The repo name must be `nvda-<ROLL_NO>` (for this user: `nvda-i200830`; roll number is a string; preserve leading zeroes). Run `gh auth status` and `git config user.name/user.email` first. If the authenticated account is not `salarshoaib`, STOP and tell the user. Commit as salarshoaib. Never use another identity.
2. **Ask once, up front (Phase 0), then proceed.** Collect all missing inputs in a single batch of questions. For anything the user cannot supply right now, continue with a clearly marked placeholder and log it in `BLOCKERS.md`. Never invent credentials, roll numbers or tokens.
3. **Never fabricate.** No fabricated evidence, receipts, test results, prompt logs, Slack deliveries or metrics. If something could not be run, say so in the evidence and in the final report.
4. **Secrets.** `.env` is gitignored. Tokens, webhooks and bearer headers must never appear in Git, logs, traces, dashboards, evidence files or your own output. Run a secret scan (e.g. `gitleaks` or a regex pre-commit hook) before every push.
5. **No external market data. No central API calls in development.** Offline mode must never contact the instructor API. All development uses the local CSV plus a mock server you write. The central API is used only in the later instructor-scheduled replay.
6. **Incremental Git history.** Small meaningful commits (conventional style), starting with `PLAN.md` BEFORE any code. Push regularly. Do not squash history. Debugging steps and fixes should be visible in history.
7. **Keep a requirements ledger.** Create `REQUIREMENTS.md`: every "must/required/mandatory" statement in the README becomes a row with ID, requirement, implementing file(s), verifying test/command, status (TODO/DONE/VERIFIED), and evidence path. Update it as you go. It drives the final audit.
8. **Maintain `prompts.jsonl` honestly** (format below) as you work. Claude Code keeps session transcripts as JSONL under `~/.claude/projects/`; copy the relevant ones, redacted (tokens, webhook URLs, emails), into `evidence/transcripts/` and link them by path from `prompts.jsonl`. For anything not covered by a transcript, write truthful per-task entries and mark any entry that is a summary rather than a raw transcript. Use `"tool": "Claude Code"` in every entry. Include failed attempts and a closing reflection (what the AI got wrong, how it was caught).
9. **Optimize for rubric marks in this order:** ML + agent + monitoring + DevOps (together 60 marks) first, then data/lifecycle, then docs/process/testing, then bonus (Kubernetes) ONLY after everything else is verified.
10. **Survive context loss.** Save this entire prompt into the repo as `docs/MASTER_PROMPT.md` (it contains no secrets, but replace the two instructor/TA email addresses with `<EMAIL_1>` and `<EMAIL_2>` before saving) create a root `CLAUDE.md` (Claude Code reads it automatically at the start of every session) that says: read `docs/MASTER_PROMPT.md`, `STATE.md` and `REQUIREMENTS.md` first and follow them, never commit secrets, and never write the instructor/TA emails into committed files; and keep a short `STATE.md` (current phase, what is done/verified, next step, open blockers) updated after every milestone commit. At the start of each phase and whenever your context is compacted or you feel unsure, re-read `docs/MASTER_PROMPT.md`, `STATE.md`, `REQUIREMENTS.md` and the spec README.
11. **Time budget:** the lab is 240 minutes. Work in the phase order below and keep a running timestamped log in `PLAN.md` ("evolution" section).

---

## Phase 0: Preflight (ask the user, then verify the environment)

Ask the user for, in ONE message (skip anything under CONFIRMED FACTS except the roll-number format check):
- Confirmation of the exact `ROLL_NO` string (see CONFIRMED FACTS).
- Path to `all_stocks_5yr.csv` on the user's machine, (the dataset is confirmed as given; do not ask about it again).
- The host OS and hardware that will run the 10-day replay (Windows/macOS Docker Desktop vs Linux), because it changes the uptime hardening (sleep, auto-start, WSL2).
- Git author email for salarshoaib (or confirm using the GitHub noreply address).
- Repo visibility and access: default PRIVATE with read access granted to the two people under ACCESS GRANTS. Ask the user for their GitHub usernames only if they know them; otherwise walk them through the email-invite steps. Do not assume any username.
- **Slack webhook (mandatory, prompt the user explicitly).** Say this: "I need a Slack Incoming Webhook URL so Alertmanager can post real alerts. If you don't have one: go to https://api.slack.com/apps -> Create New App -> From scratch -> pick a workspace you control (or the instructor-approved one) -> Incoming Webhooks -> turn on -> Add New Webhook to Workspace -> choose a channel -> copy the URL (it starts with https://hooks.slack.com/services/). Paste it here or put it in `.env` as SLACK_WEBHOOK_URL yourself." Also ask which Slack workspace/channel the alerts will post to, so both people can be added (see ACCESS GRANTS). Never echo the URL back, never commit it, never write it anywhere except the git-ignored `.env` (and the runtime secret file derived from it). If the user doesn't have it yet, build everything else, test Alertmanager routing with a local fake Slack receiver, record the Slack delivery proof as a BLOCKER, and remind the user at the end. The real Slack delivery must still be demonstrated before freeze.
- Where the stack will run for the 10-day replay (must be an always-on machine; see Phase 5).
- Tell the user: "The instructor will issue one short individualized exercise during the lab (it asks you to diagnose or verify something about your own system). Paste it to me as soon as you get it; I will answer it in challenge.md with evidence from this repo."

Then verify tooling: `docker`, `docker compose`, `git`, `gh`, `python3`, `make`, `pip`, optionally `minikube`/`kubectl`. Report anything missing immediately. Load the full file and derive `data/nvda.csv` (NVDA slice, six columns) as described under DATASET FACTS, and confirm the facts (619,040 rows, 505 tickers, NVDA 1,259 rows, date range, duplicates, nulls, OHLC rules). Report any difference from DATASET FACTS to the user.

---

## Phase 1: Plan (commit this first)

Create and commit `PLAN.md` (architecture, milestones, risks, time plan, test strategy), `DECISIONS.md` skeleton, `REQUIREMENTS.md`, `.gitignore`, `.env.example` (all keys from README plus your documented drift/quality keys; no real values), and `prompts.jsonl`. Commit before writing application code.

Required repo layout (README section "Submission"): `README.md`, `PLAN.md`, `DECISIONS.md`, `compose.yaml`, `.env.example`, `Dockerfile`(s), `.github/workflows/`, `.dvc/` + `dvc.yaml`/`*.dvc`, `src/`, `tests/`, `challenge.md`, `monitoring/` (Prometheus, Grafana, Alertmanager configs), `evidence/`, `prompts.jsonl`, `submission.json`, plus `Makefile` with `make test` and `make train`.

---

## Phase 2: Decisions to make (use these defaults unless evidence says otherwise; justify each in `DECISIONS.md` with alternatives and risks)

**Scoring reality that drives modeling:** live skill is scored as Brier score vs a fixed baseline = historical UP fraction over up to the last 60 valid labeled transitions, clipped to [0.05, 0.95]. Abstained/missed clean events get Brier loss 1. Daily stock direction is nearly random. Therefore:
- Optimize **calibrated probabilities**, not accuracy. Prefer heavy regularization and shrinkage toward the base rate.
- **Never abstain on ordinary uncertainty or mild drift** (costs a full Brier point). Abstain only when truly necessary (INVALID_DATA, INSUFFICIENT_DATA, MODEL_UNAVAILABLE). Use DRIFT_UNSAFE only for extreme, documented cases and justify it.
- Always have a guaranteed fallback: a baseline-prior predictor (rolling UP fraction) so MODEL_UNAVAILABLE is almost never needed.

**Target:** label = 1 if next valid close > current close, else 0 (ties = 0). The final visible row has no label. Direction = UP iff `probability_up > 0.5`.

**Features (scale-free only, all computed from data with date <= t, within one contiguous source; see the basis warning):** lagged log returns (1,2,3,5,10,20), rolling volatility (5,10,20), (high-low)/close, close-vs-open, close position in the day's range, volume ratio/z-score vs rolling mean (log volume), moving-average ratios, day-of-week. No future-derived features, no normalization fit on future data (fit scalers on the training window only).

**Models:** primary = regularized logistic regression; challenger = shallow HistGradientBoosting (or similar CPU model). Compare the NVDA-only, pooled and pooled-with-NVDA-upweighting candidates described in DATASET FACTS. Select by **walk-forward (expanding window) out-of-sample NVDA** log loss/Brier, accuracy, balanced accuracy, and Brier skill vs the rolling-base-rate baseline. Calibrate and shrink toward base rate (`p = base + lambda * (p_model - base)`, lambda chosen out-of-sample), clip probabilities to a safe range. If no model beats baseline out-of-sample, deploy the shrunk/baseline-leaning model and say so honestly in `DECISIONS.md`.

**Data validation (reject unsafe data rather than fabricate):** date parse/unique/chronological; open/high/low/close finite and positive; low <= open,close <= high; volume non-negative integer; null/NaN/inf; duplicate dates; fractional volume; extreme jumps flagged separately from statistical drift. Malformed data is a data-quality event, not drift. Snapshot handling: the latest snapshot is authoritative for the dates it covers; do not blindly append; keep a separate validated clean history; preserve the original raw snapshot byte-for-byte.

**Drift/bias detection (own method, fixed thresholds in code, justified in DECISIONS.md):**
- Data drift: compare recent window (e.g. last 20-30 valid bars) vs training reference using PSI and/or two-sample KS on returns, volatility and log-volume, plus a variance-ratio test. Minimum sample size required before any alert.
- Performance drift: rolling Brier/log loss of matured predictions vs baseline over a minimum number of matured labels; alert if materially worse than reference for a sustained window.
- Debounce: an alert is "new actionable" only on a state transition (or after a cooldown); cap retraining frequency so a noisy period cannot cause a retrain storm during the 10-day run. Persist drift state across restarts. Update performance stats ONLY when labels mature (next bar visible).

**Mandatory response to drift:** every new actionable drift/bias alert automatically triggers retraining (record `RETRAIN_REQUESTED`). If safe labeled data is insufficient, record a blocked attempt and automatically retry later when enough data exists. Training runs in the background so polling and on-time submission never stall.

**Quality gate (frozen in code):** a candidate is promoted only if it (a) beats the incumbent on a chronological holdout by a fixed Brier margin, (b) is not worse than the baseline predictor beyond a fixed tolerance, (c) passes sanity checks (finite probabilities in [0,1], non-degenerate dispersion, artifact reloads and reproduces predictions, hash computed). A promoted model must become the actually serving model (atomic swap, new `model_version`, new `model_sha256`, record old/new). A rejected candidate must not replace the incumbent. Keep last-known-good and baseline fallbacks. Version/hash must stay stable until the next promotion.

**Orchestration:** a single long-running agent loop in the app container: a decision policy that selects among tools (FETCH, VALIDATE, DRIFT_CHECK, RETRAIN_REQUESTED, TRAIN, QUALITY_CHECK, PROMOTE, REJECT, PREDICT, SUBMIT, ABSTAIN, ERROR), executes them, and persists traces. Use SQLite (or equivalent) on a persistent volume for state: seen events, pending payloads, receipts, drift state, model registry pointer. LLM is not required and not allowed to be a dependency (no paid keys).

---

## Phase 3: Implementation checklist (all items mandatory unless marked bonus)

### 3.1 Student API (host port 8000; FastAPI recommended)
- `GET /health` -> 200 `{status:"ok", roll_no}`.
- `GET /ready` -> 200 `{ready:true, model_version}` only if model and dependencies are ready, else 503.
- `GET /prediction/latest` -> last attempted envelope, 404 before the first attempt, no secrets.
- `GET /metrics` -> Prometheus text; required metrics, exactly named: `nvda_predictions_total{status="PREDICTED"|"ABSTAINED"}` (counts accepted records), `nvda_data_validation_failures_total`, `nvda_drift_detected` (gauge 0/1), `nvda_model_retrains_total{outcome="promoted"|"rejected"|"failed"}`, `nvda_prediction_latency_seconds` (histogram of event-processing time excluding polling), `nvda_submission_failures_total`. Expose all label series from startup (zero-initialized) plus extra useful metrics (model info, last event timestamp, evidence outbox depth, label-matured count, rolling Brier).
- `GET /agent/status` -> `{roll_no,last_event_id,state,last_action,model_version,drift_detected,last_receipt_id}` (nullable before first event). Document the state/action strings.

### 3.2 Modes and config
- `DATA_MODE=offline` (CSV only, no central calls, starts without credentials; `DATASET_PATH` points at the full multi-ticker file) and `DATA_MODE=replay` (auto-starts listener on container start, no manual steps; fails with a clear message if `MARKET_API_URL`, `MARKET_API_TOKEN`, `SESSION_ID` or `ROLL_NO` is missing). In offline mode the service trains/loads the model from the CSV, serves the student API and metrics, and never calls the instructor API (optionally it may run a local simulated replay from a held-out tail of the CSV for demos). Same `docker compose up --build -d` for both; only `.env` differs.
- Env vars from the README: `ROLL_NO, DATA_MODE, DATASET_PATH, MARKET_API_URL, MARKET_API_TOKEN, SESSION_ID, POLL_SECONDS, BARS_LIMIT (1-1500), EVIDENCE_PATH, SLACK_WEBHOOK_URL`. No hardcoded dates, credentials or roll number. Runtime settings must NOT be able to override frozen drift/quality criteria.

### 3.3 Replay listener (instructor contract v1/v2: re-read the README sections before coding)
- Poll `GET /v1/session` with `Authorization: Bearer <token>` at the advertised `poll_seconds` (fallback `POLL_SECONDS`); additive/unknown response keys ignored.
- Phases: WAITING (load model, optionally warm-up bars, no prediction), OPEN (new event: fetch `GET /v1/bars?limit=BARS_LIMIT`, verify `session_id`, `event_id`, `as_of` match the session response, otherwise discard and re-poll; validate; drift check; decide; submit before `deadline_utc`), CLOSED (nothing; wait), FINISHED (settle delayed labels using the final bar, flush logs, stop prediction polling, KEEP delivering evidence until `evidence_deadline_utc`, never crash-loop).
- Exactly ONE accepted decision per `(session_id, roll_no, event_id)`. Repeated polls are not new events. Persist the exact envelope BEFORE sending; attach the receipt on success; survive restarts without changing an accepted decision. Never submit revisions.
- Next trading date comes from the server's `next_session`; never compute it with +1 calendar day. `target_date = next_session`.
- Payload exactly per spec: `schema_version "1.0", roll_no, session_id, event_id, symbol "NVDA", as_of, target_date, status, direction, probability_up, model_version, model_sha256, trained_through, data_sha256, drift_detected, reason_code`. `data_sha256` = SHA-256 of `json.dumps(bars, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)` over the received bars sorted by date (stable). `model_sha256` = SHA-256 of the serialized model file. `model_version` must identify the artifact and stay stable until a new promotion (e.g. `nvda-v<N>-<first 8 hex of model_sha256>`). `trained_through` <= `as_of`, where `trained_through` is the latest date of ANY observation used in fitting INCLUDING the target-date close used to build labels (a row dated d is labeled with the close of the next session, so using it means the cutoff is that next session's date). Abstentions: `status "ABSTAINED"`, `direction null`, `probability_up null`, `reason_code` in {INVALID_DATA, INSUFFICIENT_DATA, MODEL_UNAVAILABLE, DRIFT_UNSAFE}; `data_sha256` null only for INVALID_DATA if serialization fails; `drift_detected` always boolean.
- HTTP handling: 201 new / 200 identical retry (same receipt) = success; 401/403 = config/auth error (log, no blind retry); 422 = contract error; 409 = closed/stale/conflict (log, no blind retry); 429/503/timeouts = retry the SAME envelope within the deadline, honoring `Retry-After`. Never mark accepted without a receipt. Never send MISSED. Never send truth.
- Target processing latency of a few seconds so the default 90 s window is never at risk. Never block a prediction on evidence upload.

### 3.4 Evidence (local logs + central delivery)
- `evidence/` runtime dir (`EVIDENCE_PATH`, persistent volume) containing UTF-8 JSON Lines: `predictions.jsonl` (one record per attempted request: `timestamp_utc, roll_no, session_id, event_id, attempt_no, payload, http_status, receipt, error`), `agent_events.jsonl` (`timestamp_utc, roll_no, session_id, event_id, action, outcome, model_version, details`), `agent_receipts.jsonl` (`payload, http_status, receipt, timestamp_utc, error`). Also archive raw received snapshots, model artifacts and provenance. No tokens in any file.
- Central evidence: `POST /v1/agent-events` with the exact v2 envelope (`schema_version, roll_no, session_id, event_id, evidence_id (unique, <=128 chars), timestamp_utc, action, outcome, model_version, details`), max 64 KiB, replay mode only. Send at least a DRIFT_CHECK per processed event plus all validation failures, alerts, retrain requests/results, quality checks, promotions/rejections, using REAL measured values (statistic, threshold, window, candidate vs incumbent metrics, gate criteria, old/new model version+hash, data version, label cutoff). Use an outbox with persistent retry (identical retry returns 200; conflicting reuse 409), delivered asynchronously until the evidence cutoff.

### 3.5 ML, DVC, MLflow
- Training script/`make train` works inside the deployment using the local CSV (offline) or currently visible data (replay). Chronological leakage-safe splits; probability output; walk-forward metrics.
- **DVC:** version an initial snapshot (the full `data/all_stocks_5yr.csv` plus the derived 1,259-row `data/nvda.csv`) and a changed snapshot (a documented, clearly labeled change, e.g. the same data plus a synthetic regime-shifted NVDA-style extension kept in a separate clearly named file/tag and used only to exercise retraining; never present synthetic rows as real NVDA data). Both versions must be recoverable by git revision + `dvc checkout`/`dvc pull`. Record hashes. Make `dvc pull` reproducible from a fresh clone using accessible storage (e.g. a small committed local remote directory / packaged cache; the data is small). Verify from a fresh clone.
- **MLflow:** run an MLflow tracking server container with a persistent volume. Real initial and subsequent training runs with params, metrics, DVC data version/hash, artifacts, and promotion record (tags/registry stage or equivalent). Also export run summaries into `evidence/mlflow/` so graders can inspect them without the container. Write `evidence/model_manifest.json` (model path/version/hash, training cutoff, dataset hash/DVC revision, MLflow run ID, validation metrics).

### 3.6 Docker/Compose/CI
- `compose.yaml`: app, mlflow, prometheus, grafana (provisioned datasource + dashboard), alertmanager, and an alert-relay if used; set a fixed top-level `name:` so named volumes keep the same names no matter which directory the stack is started from; named volumes for state/evidence/mlflow/prometheus/grafana (runtime evidence lives in the volume mounted at `/evidence`; add `scripts/export_evidence.sh` that copies it into the repo's `evidence/` folder for submission and for the post-replay collection); pin EVERY image tag (no `latest`) and lock Python dependencies (`requirements.lock`/hashes) so a restart or rebuild over 10 days can never pull something different; env-based config; healthchecks; `restart: unless-stopped`; log rotation limits; correct service networking. `docker compose down` must not delete named volumes.
- GitHub Actions (`.github/workflows/`): on push run `pytest` + `docker build`; on main/release, build and publish a **versioned** image (commit SHA + semver/tag) to GHCR as `ghcr.io/salarshoaib/nvda-<roll_no_lowercase>` using `GITHUB_TOKEN` (`packages: write`), no registry secrets in source. Make the package public if possible. Confirm the workflow actually ran green on GitHub (`gh run watch`) and the image is pullable.

### 3.7 Monitoring and alerting
- Prometheus scrapes the app. Grafana dashboard panels (provisioned as code): data-quality failures, drift gauge/statistics, prediction/abstain counts, submission failures, latency (p50/p95 via `histogram_quantile`), model lifecycle (retrains by outcome, current model version), evidence outbox depth. Verify the panel queries return data.
- Alert rules for data-quality failure, drift, submission failures, app down. **Alertmanager must really deliver to Slack.** Note: Alertmanager does not expand env vars in its config; inject the webhook via `api_url_file`/secret file rendered at container start from `SLACK_WEBHOOK_URL`, or via a relay container. Provide `make alert-test` that fires a real alert end-to-end and stores **redacted** delivery evidence (status codes, timestamps, alert names; webhook URL removed) in `evidence/alerts/`. Never commit the webhook.

### 3.8 Documentation (all must be accurate to what actually runs)
- `README.md`: start, test, train, architecture diagram, modes, endpoints, replay runbook, limitations (uncertainty, data availability, drift, no guarantee of returns, not investment advice).
- `PLAN.md` (plan + evolution), `DECISIONS.md` (alternatives, risks, debugging, policy rationale incl. drift/quality thresholds), `challenge.md` (see Phase 6), `submission.json` with keys: `challenge_path, roll_no, repo_url, plan_path, compose_path, test_command, train_command, evidence_path, prompt_log_path, model_manifest_path, ci_workflow_path`.
- `prompts.jsonl` lines with keys: `id, timestamp_utc, tool, task, prompt, response, parent_id, decision, verification, evidence_ref`. Redact secrets; no hidden chain-of-thought.

### 3.9 Bonus (do LAST, only if everything else is VERIFIED)
Kubernetes/Minikube manifests with liveness/readiness probes (`/health`, `/ready`), a Deployment with demonstrated scaling (`kubectl scale`, evidence captured). Beware: scaling the agent must not cause duplicate submissions (single-writer / leader election, or scale only the read API). Document this.

---

## Phase 4: THREE LAYERS OF VERIFICATION (all three must pass; record results under `evidence/verification/`)

### Layer 1: Static + unit tests (`make test`, runs in the container and in CI)
`pytest` with meaningful tests for at least: data validation (every invalid case), date/label leakage (features at t never use data after t; per-ticker features never cross ticker boundaries; pooled training rows from ANY ticker have target dates before the evaluated fold start; labels built from next close; ties=DOWN; last row unlabeled; `trained_through <= as_of`; scaler fit on train only), prediction contract (schema, probability in [0,1], direction rule, abstention envelope, hash computation matches the reference function), duplicate/idempotence (same event never produces a second decision; identical retry preserves payload), drift detection (fires on shifted data, silent on stationary data, min-sample guard, debounce), retrain trigger, quality gate **both outcomes** (a good candidate is promoted and becomes the serving model; a bad/poisoned candidate is rejected and the incumbent keeps serving), fallback on missing/corrupt model, endpoint contracts, metric names, config validation (replay rejects missing credentials; offline starts without them). Also run linters/type checks (e.g. `ruff`, `mypy` if practical) and the secret scan.

### Layer 2: Integration / end-to-end against your own mock instructor server
Write a mock server implementing the full contract (session, bars, predictions with 201/200/409/422/401/403/429+Retry-After/503, agent-events with 201/200/409/413) with scripted scenarios, and run the **real Compose stack in replay mode** against it. Scenarios: clean progression through many events; malformed bars (null close, duplicate date, negative volume, bad OHLC) -> INVALID_DATA abstain + validation failure evidence; a later repaired earlier bar (latest snapshot authoritative, raw preserved); volatility/return/volume shift -> drift alert -> automatic retrain -> promotion; a poisoned shift -> candidate rejected, incumbent kept; insufficient labels -> blocked then auto-resume; event id changing between session and bars calls; repeated polls of the same event; transient 503/429 and timeout retries with identical payloads; 409 handling; **container kill/restart mid-event and mid-retrain** (no duplicate or changed decisions, state recovered, model reloaded); FINISHED handling (labels settled, evidence continues, no crash). Assert on `predictions.jsonl`, `agent_events.jsonl`, `agent_receipts.jsonl`, Prometheus metrics, `/agent/status`, and mock-server receipts. Include the real Slack alert test here.

### Layer 3: Independent fresh-clone acceptance + requirements audit + soak
1. From the pushed GitHub repo, `git clone` into a clean temp directory (not your working tree), create `.env` from `.env.example` (offline mode), run exactly `docker compose up --build -d`, wait for health, hit every endpoint, check Prometheus targets, Grafana dashboard queries, MLflow runs, `dvc pull`, `make test`, `make train`. Then switch only the `.env` to replay against the mock and repeat the key scenarios.
2. Write `scripts/audit.py` that walks `REQUIREMENTS.md` and the README checklists, runs/inspects the verifying command or artifact for each row, and emits `evidence/verification/traceability.md` (requirement -> evidence -> PASS/FAIL). **Zero FAIL and zero unverified rows allowed.** Any row you cannot satisfy must be listed in `BLOCKERS.md` and in the final report.
3. Adversarial self-review: spawn a fresh subagent (Claude Code's Task/subagent feature) with no knowledge of your implementation choices, or open a fresh session, and give it the README plus the repo with the instruction "find every way this violates the README"; fix findings and record them in `DECISIONS.md`.
4. Accelerated soak/chaos run: simulate at least 10 days of operation against the mock with a compressed event rate (hundreds of events, plus idle gaps of simulated hours/days between releases, since the instructor releases events manually and irregularly), randomly restart containers and inject 429/503s; confirm zero missed events, zero duplicates, bounded disk/memory, stable metrics, no log explosion.

Do not declare completion until all three layers are green. Fix, re-run, and re-record.

---

## Phase 5: Long-running deployment hardening (the replay runs unattended for 10 DAYS, confirmed)

The README does not state the replay duration, but the user has confirmed the server must stay active for **10 days**. The instructor announces the exact start date and number of events later. Design for 10 days of continuous, unattended operation with zero missed events:
- `restart: unless-stopped` on every service; Docker enabled on boot; healthchecks that actually detect a stuck agent loop (heartbeat metric), not just process liveness.
- Bounded log and metric growth: Docker log rotation, Prometheus retention limits, JSONL/evidence rotation strategy that never loses unsent evidence, SQLite WAL + backups of state.
- No memory/FD leaks in the poll loop; backoff with jitter; never crash on a malformed response; handle session change (new `session_id`) and FINISHED gracefully; keep the evidence outbox draining after FINISHED until `evidence_deadline_utc`.
- Clock/time: use server `deadline_utc`; keep container time synced; all timestamps RFC3339 UTC.
- Host guidance in the README runbook: the host must not sleep, must have stable outbound internet (no inbound port needed), enough disk, and Docker auto-start after reboot. Recommend an always-on machine or cheap VPS if the user's laptop cannot stay on. Include a pre-replay checklist and a post-replay evidence-collection checklist (`docker compose ps/logs`, copying the evidence volume).
- Idle-period safety: the instructor releases sessions manually, so the agent may sit in WAITING/CLOSED for hours or days. Verify no connection leaks, token/connection reuse failures, or log spam during long idles, and that polling resumes instantly when the next event opens.
- Provide a `scripts/healthwatch.sh` (or an extra lightweight container) that checks `/health`, `/ready`, the heartbeat metric and Prometheus targets and posts a Slack alert if the agent loop stalls or any container is down.
- Provide `scripts/preflight.sh` that validates `.env`, connectivity to `MARKET_API_URL` (a GET to `/v1/session` only, NO predictions), disk space and service health before replay.

---

## Phase 6: Individualized engineering exercise and freeze

- **What the individualized exercise is:** per the README (section 6), the instructor issues one short, individualized engineering exercise DURING the lab. It tests diagnosis and verification against the student's OWN work (not a new feature or technology); everyone gets equivalent difficulty. The response and supporting evidence go in `challenge.md` by the final deadline, and it is worth 2 marks. Tell the user plainly that they must watch for it and paste it to you the moment it arrives. It is not something you can guess in advance.
- When the user pastes the individualized exercise, answer it in `challenge.md` using diagnosis and verification against THIS repo's actual code, with commands and observed outputs as evidence. Do not copy generic text. If it is not available yet, leave a `BLOCKERS.md` entry and remind the user at the end.
- **Freeze procedure:** final full run of all three layers on the exact final commit; update `evidence/` exports and `submission.json`; ensure CI is green and the GHCR image is published; confirm both people in ACCESS GRANTS have accepted GitHub access and are members of the Slack alert channel; tag the final commit; print the **final commit SHA** (it cannot live inside `submission.json`). After freeze: no source changes, no threshold tuning; only `.env` connection settings and autonomous state updates are allowed.

---

## Final deliverable report (print at the end)

1. Repo URL and final commit SHA, GHCR image tag/digest, CI run URL.
2. The requirements traceability summary (counts PASS/FAIL/BLOCKED) and path to `traceability.md`.
3. Results of Layer 1, 2, 3 with the commands to reproduce each.
4. The key decisions made (model, features, drift method + thresholds, quality gate) in a few lines each, and the honest out-of-sample numbers (accuracy, balanced accuracy, Brier, Brier skill vs baseline).
5. Everything the human must still do (provide the instructor `.env` values at replay, keep the host up, paste the exercise, submit repo URL + SHA through the instructor's channel, accept/confirm the GitHub invitations and Slack channel membership for the two people in ACCESS GRANTS).
6. Known limitations and anything not verified, stated plainly.

Begin with Phase 0 now.
