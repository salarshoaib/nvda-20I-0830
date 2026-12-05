# DECISIONS

Each decision lists the choice, the alternatives considered, the risks, and how it was checked. Numbers quoted
here come from runs whose outputs are stored under `evidence/`; nothing is estimated without saying so.

## D0. Source of truth and conflicts with my working notes

The instructor README is authoritative. My working notes (`docs/MASTER_PROMPT.md`) were written before the
user confirmed some details; conflicts resolved in favour of the README / the user's confirmation:

| Topic | Working notes | Decision | Why |
|---|---|---|---|
| Roll number | `i200830` | `20I-0830` | User confirmed the README format (`22I-0123` style). |
| Repo name | `nvda-i200830` | `nvda-20I-0830` | README: `nvda-<ROLL_NO>`. GHCR paths must be lowercase: `ghcr.io/salarshoaib/nvda-20i-0830`. |
| Visibility | private + invites | public | User's choice; public also gives the instructor read access without accepting an invite. Invites are still sent. |
| Dataset | full multi-ticker file as auxiliary training data | NVDA only, `DATASET_PATH=/data/nvda.csv` | User instruction mid-lab: "clean the dataset, we need only nvda". Matches the README ("the complete NVDA historical CSV"). |

`scripts/prepare_data.py` filters `Name == 'NVDA'` from the supplied `all_stocks_5yr.csv`, keeps the six README
columns, validates every row with the service's own validator (1,259 rows, 0 rejected) and records the source
file's SHA-256 and null counts in `data/nvda.provenance.json`. The multi-ticker file is not used for training and
is not committed (it stays outside the repository).

## D1. Problem framing and baseline

- Label: `1` if the next valid close is strictly greater than today's close, ties DOWN; the last visible row has
  no label (`features.make_labels`, tested).
- The grader scores Brier skill against the rolling 60-transition UP fraction clipped to [0.05, 0.95], and an
  abstention on a clean event costs a Brier loss of 1. So the objective is **calibrated probability, never much
  worse than the baseline**, not accuracy. The service computes the same baseline (`features.base_rate_now`) and
  uses it as the shrinkage target and as the always-available fallback predictor (`baseline-prior-v1`).

## D2. Features (scale-free, causal, per source)

Log returns over 1, 2, 3, 5, 10 and 20 days and the previous day's return, rolling volatility (5, 10, 20),
volatility ratio, log(high/low), log(close/open), close location in the day's range, overnight gap, log-volume
z-score and 5-vs-20-day log-volume ratio, log(close / SMA 10, 20, 50), day-of-week dummies (25 features).
Every feature at row t uses rows <= t only (test: changing future rows leaves past features identical). No raw
price or volume levels, so a different price adjustment basis in the replay leaves the price features unchanged
(test: prices x0.25 give identical features). Features are computed separately per source (dev CSV vs replay API
history) and never across the seam; for dates the API covers, API rows win. Winsorisation quantiles and the
scaler are fitted on the training window only (tested).
Rejected alternatives: raw OHLCV levels (basis-dependent), market/cross-sectional inputs (not available at
inference; user asked for NVDA only), indicator libraries (no gain over these primitives, extra dependency).

## D3. Model selection (walk-forward, past-only)

Expanding-window walk-forward with quarterly folds from 2015-07-01; a fold trains only on rows whose **target
date** is before the fold start. Selection uses test days before 2017-02-01 (400 days); an untouched holdout from
2017-02-01 to 2018-02-07 (256 days) is only reported. Source: `scripts/experiment.py` ->
`evidence/ml/walkforward.json` (also logged to MLflow with the initial training run).

| Candidate (lambda = weight on the model vs base rate) | Selection Brier | Selection skill | Holdout Brier | Holdout skill | Holdout acc | Holdout bal. acc |
|---|---:|---:|---:|---:|---:|---:|
| Baseline (rolling 60 base rate) | 0.2495 | 0 | 0.2513 | 0 | 0.535 | 0.488 |
| **LR C=0.01, lambda 0.25 (chosen)** | 0.2472 | +0.0092 | **0.2499** | **+0.0056** | 0.574 | 0.516 |
| LR C=0.01, lambda 0.5 (lowest selection Brier) | 0.2465 | +0.0119 | 0.2490 | +0.0091 | 0.570 | 0.511 |
| LR C=0.01, unshrunk | 0.2499 | -0.0018 | 0.2487 | +0.0102 | 0.535 | 0.492 |
| LR C=0.1, lambda 0.25 | 0.2475 | +0.0078 | 0.2502 | +0.0042 | 0.566 | 0.510 |
| LR C=1, lambda 0.25 | 0.2478 | +0.0067 | 0.2502 | +0.0043 | 0.562 | 0.508 |
| HistGradientBoosting depth 2, lambda 0.25 | 0.2475 | +0.0081 | 0.2507 | +0.0021 | 0.551 | 0.492 |
| HistGradientBoosting depth 2, unshrunk | 0.2572 | -0.0310 | 0.2549 | -0.0144 | 0.523 | 0.490 |

Rule, fixed before looking at the holdout: lowest selection Brier, then the simplest LR configuration (strongest
regularisation, smallest lambda) within one bootstrap standard error of it. lambda 0.5 had the lowest selection
Brier; lambda 0.25 is within 1 SE and more conservative, so it was chosen. The holdout happens to favour lambda 0.5
and the unshrunk LR slightly; the choice was not changed after seeing it. Holdout Brier difference vs baseline:
-0.0014, bootstrap 95% CI [-0.0034, +0.0006]: **the edge is small and not statistically significant.** Unshrunk
boosting is clearly worse than the baseline (selection skill -3.1%), which is why shrinkage is used. Holdout log
loss 0.6930 vs 0.6959. Coverage on dev data is 100%.

## D4. Drift / bias detection (frozen in `policy.py`)

Data drift is computed on the replay source's own clean history: recent window = last 30 valid returns,
reference = the 250 before it; no decision with fewer than 20 recent or 100 reference returns. Detected if any:
two-sample KS on returns p < 0.001; robust volatility ratio (MAD recent / MAD reference) > 2.0 or < 0.4;
|mean return z| > 4; |log-volume median shift| > 2.5 robust SDs. All statistics use returns or log-volume
differences, so a price re-scaling is invisible. Performance drift (bias): over the last 30 matured forecasts (at
least 20), model Brier minus baseline Brier > 0.05. Statistics update only when labels mature.

Calibration on real NVDA history (`scripts/drift_calibration.py` -> `evidence/ml/drift_calibration.json`):
false alarms on 1.1% of days; detection of injected shifts: volatility x2.5 83%, volume x3 74%, mean +0.6%/day 9%
(low power is inherent with 30 noisy returns), price x0.25 re-scaling 1.3% (same as the no-change rate).

Debugging note: the first version used the standard-deviation ratio and false-alarmed on 3.5% of days because a
single genuine earnings jump (e.g. +26% on 2016-11-11) inflates the SD; switching to the MAD ratio cut that to
0.9% and raised volatility detection from 71% to 83%.

Malformed rows are a data-quality event: removed before drift is computed, counted in
`nvda_data_validation_failures_total` (deduplicated per row), never treated as drift.

## D5. Mandatory response: retrain, gate, promote or reject

- Debounce: an alert is new and actionable on a clear -> detected transition, or again after 10 events of
  continuous detection. Each new actionable alert writes `RETRAIN_REQUESTED` and queues a persisted retrain.
- At most one retrain start per 5 events; training runs in a separate process, so polling and submission continue.
- Safe-data rule: at least 120 labeled rows from the API source; the gate holdout is the newest labeled rows
  (at most 30) that are newer than the serving model's `trained_through`, and at least 5 such fresh rows are
  required (changed from 20, see D11). Otherwise the attempt is recorded as `BLOCKED_INSUFFICIENT_DATA` and retried
  automatically on later events (the request stays persisted).
- Candidate: same model family, fitted on dev + replay rows whose target date precedes the holdout, with
  exponential recency weights (half-life 250 rows) so that after drift it leans on the newest regime.
- Quality gate (`gate.py`), all must pass: candidate Brier <= incumbent Brier - 0.0005 on the holdout; candidate
  Brier <= baseline Brier + 0.005; probabilities finite in [0,1]; non-degenerate (std > 1e-6); the saved artifact
  reloads and reproduces its predictions exactly; SHA-256 computed.
- Pass -> atomic registry pointer swap: new `model_version` `nvda-v<N>-<sha8>`, new `model_sha256`, `PROMOTE`
  evidence with old/new version and hash and `serving_confirmed`; the next prediction carries the new version;
  MLflow run tagged `stage=production`. Fail -> `REJECT`, artifact renamed `rejected-*` (kept for provenance,
  never served), incumbent keeps serving, MLflow run tagged `stage=rejected`. Fallback chain: current -> last
  known good (corrupt/missing artifact) -> `baseline-prior-v1`.
- Both outcomes are demonstrated end to end through the agent with a real drift event in
  `tests/test_agent_replay.py` (`test_drift_retrain_gate_promotes_and_new_model_serves`,
  `test_drift_retrain_gate_rejects_poisoned_candidate_incumbent_keeps_serving`,
  `test_drift_triggers_retrain_blocked_then_resumes`) and at gate level in `tests/test_contract_drift_gate.py`.
- The promoted artifact is the gated one (not a refit on all data): what was measured is what is served. The cost
  is that the newest 30 rows are not in the weights; the rolling base rate still adapts immediately.

## D6. Abstention policy

Abstain only with `INVALID_DATA` (the `as_of` bar missing, malformed or duplicated, or the snapshot not
serialisable). Never for uncertainty or drift: when the model cannot be used (trained beyond `as_of`, too little
history for features, or extreme volatility drift above 6x) the base-rate predictor is submitted instead, because
a base-rate forecast costs about 0.25 Brier and an abstention costs 1. `DRIFT_UNSAFE`, `INSUFFICIENT_DATA` and
`MODEL_UNAVAILABLE` are supported by the envelope code but not emitted by this policy.

## D7. Snapshot handling

The raw `/v1/bars` body is archived byte-for-byte per event (`evidence/snapshots/`). The latest snapshot is
authoritative for its dates: valid rows are upserted, dates whose latest version is invalid are removed, a later
repair restores them; older dates outside the window are kept. `data_sha256` uses the README reference
serialisation of the received bars.

## D8. Idempotence and delivery

SQLite (WAL) with primary key `(session_id, event_id)`; the envelope is stored before the first POST and a
restart re-sends the identical stored payload, never a new forecast. 201/200 with a receipt = accepted;
429/503/transport errors are retried until `deadline_utc` in server time (offset from the HTTP `Date` header,
added after the development laptop's clock was found 10 hours off); 401/403/409/422 stop with an error record.
Central evidence goes through a persistent outbox keyed by `evidence_id` (`<event>-<action>-<seq>`), retried with
backoff until `evidence_deadline_utc`, never blocking predictions.

## D9. Operations for a 10-day unattended run

`restart: unless-stopped` everywhere; the app healthcheck includes the agent heartbeat metric; Docker log rotation
(10 MB x 5 files); Prometheus retention 30 days / 2 GB; pinned image tags and `requirements.lock` so a rebuild
cannot change behaviour; fixed compose project name so volumes keep their names; bad config never crash-loops.

## D10. Risks

| Risk | Mitigation / status |
|---|---|
| Model worse than baseline in the replay regime | shrinkage 0.25, performance-drift alert, gate requires not worse than baseline |
| Retraining never possible (too few events) | D11: 5 fresh rows suffice; blocked attempts recorded and retried |
| Drift not visible within a short replay | 30-bar window needs roughly 15+ post-shift bars (D11); documented |
| Host clock skew | server time from the HTTP Date header |
| Slack webhook not yet provided | BLOCKERS.md B1; fake receiver for local routing tests |
| Host availability for 10 days | BLOCKERS.md B3 |

## D11. Changes after the adversarial review (2026-12-05)

An independent review (a separate agent reading only the README and the code) found these; each was fixed or
is documented here.

- **Retrain could never reach the gate in the real replay.** The warm-up `/v1/bars` returns development history,
  so only replay events are newer than the incumbent's `trained_through`. A 10-trading-day replay yields at most
  about 9 such labeled rows, and the gate required 20, so every retrain would have ended `BLOCKED`. Now 5 fresh
  rows are enough. The candidate is recency-weighted (otherwise, trained on the same history, it would be almost
  identical to the incumbent and could never win). Honest caveat: a 5 to 9 row holdout has little statistical
  power, so the gate is deliberately biased towards keeping the incumbent (it must win by 0.0005 Brier and must
  not be worse than the baseline). New test with the default policy:
  `test_short_replay_drift_reaches_gate_decision_with_default_policy`.
- **Drift needs time to show.** The data-drift window is 30 bars, calibrated on history (D4) for about 1%
  false alarms per day. A volatility x4 shift is detected after about 15 to 26 post-shift bars (Layer 2 and
  the tests), not in the first few. I did not shorten the window at the last minute without recalibrating it,
  because that would raise false alarms in an unvalidated way. Performance drift needs 20 matured labels, so in a
  10-day replay it cannot trigger. Both are limitations, not hidden.
- **Retry-After could be undercut** (jitter could shorten it; session waits capped at 30 s; bars 429 ignored it).
  Now jitter only lengthens a Retry-After wait, there is no cap, and a rate-limited bars fetch returns its
  Retry-After to the poll loop. If Retry-After would land past `deadline_utc`, the decision is marked EXPIRED
  rather than retried early. Test: `test_retry_after_is_never_undercut`.
- **Lost receipt after the last attempt timed out.** An EXPIRED decision now gets one identical retry after the
  event closes, which recovers the receipt if the server had in fact accepted it.
- **`make test` inside the deployment failed** (22 errors) because the image had no data and CI hid it by
  mounting `./data` (and the e2e step piped through `tail`). The image now carries `data/*.dvc` and the 120 KB
  packaged DVC cache, CI runs the in-image tests without mounts, and the e2e step uses `pipefail`.
- **After FINISHED** the session is polled every 300 s (liveness only); no bars are fetched; the outbox keeps
  draining until `evidence_deadline_utc`.
- **Not changed, by choice:** when the model cannot be used, the base-rate predictor is submitted under its own
  registered version `baseline-prior-v1` with its own hash (D6). The `model_version` therefore names the artifact
  that actually produced the probability; it is not a promotion and is never written as one.
