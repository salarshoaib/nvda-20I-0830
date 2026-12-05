# Hosting the 10-day replay

The laptop cannot be relied on for 10 unattended days, so the stack runs on an always-on VM.

**Recommended free option: Oracle Cloud "Always Free" Ampere A1 VM** (arm64, up to 4 OCPU / 24 GB RAM, 200 GB
disk, no time limit). The app image is published for both linux/amd64 and linux/arm64. Account creation needs
a card for identity verification (Always Free resources are not charged); the account owner must create it.

Steps:
1. Create an Ubuntu 22.04/24.04 instance (shape VM.Standard.A1.Flex, 2-4 OCPU, 12-24 GB), add your SSH key.
   No inbound port is needed (the agent only makes outbound HTTPS calls). Keep port 22 for SSH only.
2. `ssh ubuntu@<ip>` then run `deploy/setup_vm.sh` (installs Docker + chrony, clones the `final` tag, installs a
   systemd unit that starts the stack at boot, and a 5-minute healthwatch cron that posts to Slack).
3. Fill `.env` with the instructor values and the Slack webhook, run `sh scripts/preflight.sh`, then
   `sudo systemctl start nvda-stack`.
4. Watch: `docker compose ps`, `curl localhost:8000/agent/status`; Grafana via SSH tunnel
   `ssh -L 3000:localhost:3000 ubuntu@<ip>`.
5. After the evidence cutoff: `sh scripts/export_evidence.sh` and copy `evidence/runtime/` off the VM.

Alternatives considered: Google Cloud e2-micro (free, but 1 GB RAM is too small for app + MLflow + Prometheus +
Grafana + Alertmanager), AWS free tier (credits-based for new accounts, time-limited), free PaaS tiers (sleep when
idle and do not run Docker Compose stacks).
