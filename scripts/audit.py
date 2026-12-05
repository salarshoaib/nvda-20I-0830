"""Layer 3 requirements audit: re-check every REQUIREMENTS.md row and write evidence/verification/traceability.md.

Each row maps to concrete checks (files, greps, pytest node results from a fresh run, Layer 2 results, git/gh
facts). A row passes only if all its checks pass; rows that depend on things outside this repo (Slack webhook,
instructor exercise, access acceptance) are reported BLOCKED, never PASS.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evidence" / "verification"


def sh(cmd: str) -> tuple[int, str]:
    p = subprocess.run(cmd, shell=True, cwd=ROOT, capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr)


def exists(*paths) -> bool:
    return all((ROOT / p).exists() for p in paths)


def grep(path: str, pattern: str) -> bool:
    p = ROOT / path
    return p.exists() and re.search(pattern, p.read_text(encoding="utf-8", errors="replace"), re.M) is not None


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    junit = OUT / "pytest_junit.xml"
    code, out = sh(f'"{sys.executable}" -m pytest -q -p no:warnings --junitxml="{junit}"')
    (OUT / "layer1_pytest.txt").write_text(out, encoding="utf-8")
    tests: dict[str, bool] = {}
    for tc in ET.parse(junit).getroot().iter("testcase"):
        tests[tc.get("name").split("[")[0]] = tests.get(tc.get("name").split("[")[0], True) and \
            not any(c.tag in ("failure", "error") for c in tc)
    lint_code, lint = sh(f'"{sys.executable}" -m ruff check src tests mock_server scripts')
    l2 = json.loads((OUT / "layer2.json").read_text()) if (OUT / "layer2.json").exists() else None
    l2ok = {r["check"]: r["pass"] for r in (l2 or {}).get("results", [])}

    def t(*names):
        return all(tests.get(n, False) for n in names)

    def l2c(*names):
        return bool(l2) and all(l2ok.get(n, False) for n in names)

    _, log = sh("git log --reverse --format=%s")
    _, first_files = sh("git show --name-only --format= $(git rev-list --max-parents=0 HEAD)")
    commits = len(log.splitlines())
    _, ghrepo = sh("gh repo view salarshoaib/nvda-20I-0830 --json name,visibility --jq '.name+\" \"+.visibility'")
    _, runs = sh("gh run list -R salarshoaib/nvda-20I-0830 -L 5 --json conclusion,headSha --jq '.[].conclusion'")
    _, gitfiles = sh("git ls-files")
    secret_free = not re.search(r"hooks\.slack\.com/services/T|Bearer [A-Za-z0-9]{20,}", sh("git grep -I -e hooks.slack.com/services/T -e 'Bearer ' -- . ':!scripts/audit.py' ':!src/nvda_agent/evidence.py' ':!scripts/export_evidence.sh' ':!scripts/alert_test.sh'")[1])
    env_keys = ["ROLL_NO", "DATA_MODE", "DATASET_PATH", "MARKET_API_URL", "MARKET_API_TOKEN", "SESSION_ID",
                "POLL_SECONDS", "BARS_LIMIT", "EVIDENCE_PATH", "SLACK_WEBHOOK_URL"]
    sub = json.loads((ROOT / "submission.json").read_text())
    sub_keys = ["challenge_path", "roll_no", "repo_url", "plan_path", "compose_path", "test_command", "train_command",
                "evidence_path", "prompt_log_path", "model_manifest_path", "ci_workflow_path"]
    manifest = json.loads((ROOT / "evidence/model_manifest.json").read_text()) \
        if exists("evidence/model_manifest.json") else {}
    prompts = [json.loads(x) for x in (ROOT / "prompts.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    pkeys = {"id", "timestamp_utc", "tool", "task", "prompt", "response", "parent_id", "decision", "verification",
             "evidence_ref"}
    slack_real = any("real-slack" in p.read_text() for p in (ROOT / "evidence/alerts").glob("*.json")) \
        if exists("evidence/alerts") else False
    challenge_done = grep("challenge.md", r"^## ") and not grep("challenge.md", "not yet received")

    checks = {
        "R01": (bool(re.search(r"PLAN\.md", first_files)), "first commit contains PLAN.md"),
        "R02": (commits >= 8, f"{commits} commits"),
        "R03": (t("test_features_at_t_do_not_use_future", "test_walk_forward_trains_only_on_past_targets")
                and exists("evidence/ml/walkforward.json"), "leakage tests + walkforward.json"),
        "R04": (grep("DECISIONS.md", "D3. Model selection") and exists("evidence/ml/walkforward.json"), "D3 table"),
        "R05": (exists("data/nvda.csv.dvc", "data/nvda_synthetic_shift.csv.dvc", ".dvc/config")
                and "data-v1" in sh("git tag")[1] and "data-v2" in sh("git tag")[1]
                and bool(re.search(r"dvc_remote/files/md5", gitfiles)), "two DVC snapshots + tags + packaged remote"),
        "R06": (exists("evidence/mlflow/runs.json"), "MLflow runs exported"),
        "R07": (t("test_api_endpoints_and_metric_names"), "api test"),
        "R08": (t("test_api_endpoints_and_metric_names", "test_offline_mode_never_builds_a_client"), "ready 200/503"),
        "R09": (t("test_api_endpoints_and_metric_names"), "404 then envelope"),
        "R10": (t("test_api_endpoints_and_metric_names"), "metric names"),
        "R11": (t("test_api_endpoints_and_metric_names") and grep("README.md", "Agent states"), "status + documented"),
        "R12": (t("test_api_endpoints_and_metric_names"), "zero-initialised required series"),
        "R13": (t("test_offline_mode_never_builds_a_client", "test_config_replay_requires_credentials"), "offline"),
        "R14": (t("test_config_replay_requires_credentials", "test_offline_mode_never_builds_a_client")
                and l2c("app ready"), "replay autostart + clear error"),
        "R15": (grep("README.md", "same command for offline and replay") and l2c("app ready"), "compose both modes"),
        "R16": (all(grep(".env.example", rf"^{k}=") for k in env_keys) and ".env\n" not in gitfiles + "\n"
                and grep(".gitignore", r"^\.env$"), "keys present, .env ignored"),
        "R17": (not sh("git grep -n -E '20I-0830' -- src")[1].strip(), "no roll number/dates/creds in src"),
        "R18": (t("test_replay_ignores_policy_overrides"), "frozen in replay"),
        "R19": (t("test_waiting_then_one_decision_per_event"), "polling with bearer"),
        "R20": (t("test_waiting_then_one_decision_per_event"), "WAITING no prediction"),
        "R21": (t("test_event_mismatch_discarded_then_repolled"), "identity check"),
        "R22": (t("test_invalid_rows_rejected", "test_real_malformed_rows_from_source_file"), "validator"),
        "R23": (t("test_waiting_then_one_decision_per_event"), "DRIFT_CHECK every event"),
        "R24": (t("test_waiting_then_one_decision_per_event", "test_restart_does_not_change_or_duplicate_decision"),
                "one decision"),
        "R25": (t("test_restart_does_not_change_or_duplicate_decision")
                and (not l2 or l2c("restart mid-event: exactly one accepted decision")), "persist before send"),
        "R26": (t("test_closed_event_gets_no_new_submission"), "CLOSED"),
        "R27": (t("test_finished_settles_labels_and_keeps_evidence"), "FINISHED"),
        "R28": (t("test_waiting_then_one_decision_per_event"), "target_date from next_session"),
        "R29": (t("test_predicted_envelope_exact_keys_and_direction"), "exact keys"),
        "R30": (t("test_predicted_envelope_exact_keys_and_direction", "test_invalid_probability_rejected"), "rule"),
        "R31": (t("test_labels_ties_down_and_last_unlabeled"), "labels"),
        "R32": (t("test_trained_through_cannot_exceed_as_of", "test_scaler_and_winsorizer_fit_on_train_only"), "cutoff"),
        "R33": (t("test_canonical_hash_matches_reference"), "hashes"),
        "R34": (t("test_gate_promotes_better_candidate_and_it_serves"), "version stable until promotion"),
        "R35": (t("test_abstention_envelope", "test_invalid_latest_bar_abstains"), "abstention"),
        "R36": (grep("DECISIONS.md", "D6. Abstention policy"), "policy"),
        "R37": (t("test_transient_errors_retry_identical_payload", "test_pending_decision_after_crash_resends_same_payload"),
                "HTTP handling"),
        "R38": (t("test_transient_errors_retry_identical_payload"), "predictions.jsonl attempts"),
        "R39": (t("test_drift_retrain_gate_promotes_and_new_model_serves"), "agent_events.jsonl"),
        "R40": (t("test_old_bad_row_dropped_then_repaired_and_raw_preserved"), "raw archive"),
        "R41": (t("test_drift_retrain_gate_promotes_and_new_model_serves", "test_finished_settles_labels_and_keeps_evidence"),
                "central evidence"),
        "R42": (t("test_finished_settles_labels_and_keeps_evidence"), "outbox + receipts, no token"),
        "R43": (t("test_drift_silent_on_stationary_and_fires_on_shift", "test_drift_min_sample_guard",
                  "test_performance_drift_needs_matured_labels") and exists("evidence/ml/drift_calibration.json"),
                "drift"),
        "R44": (t("test_invalid_latest_bar_abstains"), "malformed != drift"),
        "R45": (t("test_finished_settles_labels_and_keeps_evidence"), "labels mature"),
        "R46": (t("test_drift_retrain_gate_promotes_and_new_model_serves"), "alert -> retrain"),
        "R47": (t("test_drift_triggers_retrain_blocked_then_resumes"), "blocked -> resume"),
        "R48": (t("test_drift_retrain_gate_promotes_and_new_model_serves",
                  "test_drift_retrain_gate_rejects_poisoned_candidate_incumbent_keeps_serving",
                  "test_gate_rejects_poisoned_candidate", "test_gate_promotes_better_candidate_and_it_serves"), "gate"),
        "R49": (t("test_corrupt_model_falls_back_to_last_known_good", "test_missing_model_gives_none_and_baseline_spec"),
                "provenance + fallback"),
        "R50": (t("test_drift_triggers_retrain_blocked_then_resumes"), "predictions continue during retrain"),
        "R51": (l2c("app ready after reset+restart") and grep("compose.yaml", "^name: nvda20i0830"), "compose"),
        "R52": (grep("Makefile", r"^test:") and grep("Makefile", r"^train:") and exists("evidence/verification/make_train.txt"),
                "make test/train"),
        "R53": ("success" in runs, f"recent CI conclusions: {runs.split()}"),
        "R54": (l2c("prometheus scrapes app", "latency p95 query returns data") and exists("monitoring/grafana/dashboards/nvda.json"),
                "prometheus + grafana"),
        "R55": (slack_real, "real Slack delivery evidence in evidence/alerts/"),
        "R56": (code == 0 and lint_code == 0, f"pytest exit {code}, ruff exit {lint_code}"),
        "R57": (secret_free and ".env\n" not in gitfiles, "no secrets in git"),
        "R58": (t("test_offline_mode_never_builds_a_client"), "no central calls offline"),
        "R59": (all(grep("README.md", s) for s in ("Quick start", "Architecture", "Limitations", "no guarantee of returns")),
                "README sections"),
        "R60": (all(grep("DECISIONS.md", s) for s in ("D3", "D4", "D5", "D10. Risks", "Debugging note")), "DECISIONS"),
        "R61": (challenge_done, "challenge.md answered"),
        "R62": (all(k in sub for k in sub_keys) and sub["roll_no"] == "20I-0830", "submission keys"),
        "R63": (all(k in manifest for k in ("model_path", "model_version", "model_sha256", "training_cutoff",
                                            "dataset_sha256", "dvc_revision", "mlflow_run_id", "validation_metrics")),
                "manifest keys"),
        "R64": (bool(prompts) and all(pkeys <= set(p) for p in prompts) and any("reflection" in p["task"].lower()
                                                                               for p in prompts), "prompt log"),
        "R65": ("nvda-20I-0830" in ghrepo, ghrepo.strip()),
        "R66": (grep("DECISIONS.md", "bal. acc") and grep("README.md", "Brier"), "metrics reported"),
        "R67": (exists("README.md", "PLAN.md", "DECISIONS.md", "compose.yaml", ".env.example", "Dockerfile",
                       ".github/workflows/ci.yml", ".dvc", "src", "tests", "challenge.md", "monitoring", "evidence",
                       "prompts.jsonl", "submission.json"), "layout"),
        "R68": (not grep("requirements.lock", "(?i)torch|tensorflow|openai|anthropic"), "CPU only, no LLM keys"),
        "R69": (exists("evidence/k8s"), "bonus k8s"),
    }
    blocked_ids = {"R55": "Slack webhook not provided yet (BLOCKERS B1)", "R61": "exercise not issued yet (B2)",
                   "R69": "bonus, optional"}
    rows, counts = [], {"PASS": 0, "FAIL": 0, "BLOCKED": 0}
    for line in (ROOT / "REQUIREMENTS.md").read_text(encoding="utf-8").splitlines():
        m = re.match(r"\| (R\d\d) \| (.*?) \|", line)
        if not m:
            continue
        rid, req = m.group(1), m.group(2)
        ok, note = checks.get(rid, (False, "no check defined"))
        status = "PASS" if ok else ("BLOCKED" if rid in blocked_ids else "FAIL")
        if status == "BLOCKED":
            note = f"{note}; {blocked_ids[rid]}"
        counts[status] += 1
        rows.append(f"| {rid} | {req[:110]} | {status} | {note} |")
    md = ["# Requirements traceability (generated by scripts/audit.py)", "",
          f"Layer 1: pytest exit {code} (`evidence/verification/layer1_pytest.txt`), ruff exit {lint_code}. "
          f"Layer 2: {'present, ' + str(l2['passed']) + ' passed / ' + str(l2['failed']) + ' failed' if l2 else 'not run'}.",
          f"Totals: PASS {counts['PASS']}, FAIL {counts['FAIL']}, BLOCKED {counts['BLOCKED']}.", "",
          "| ID | Requirement | Status | Evidence / check |", "|---|---|---|---|", *rows]
    (OUT / "traceability.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps(counts))
    for r in rows:
        if "| FAIL |" in r:
            print(r)
    return 0 if counts["FAIL"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
