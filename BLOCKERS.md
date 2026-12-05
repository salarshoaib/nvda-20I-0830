# BLOCKERS

| ID | Blocker | Owner | Status |
|---|---|---|---|
| B1 | Slack webhook provided by the user (git-ignored `.env` only). A test alert posted through Alertmanager reached Slack: notifications 0 -> 1, 0 failed (`evidence/alerts/alert_test_20261205T081732Z.json`). Rule-fired alerts on the live host depend on B3. | - | RESOLVED |
| B2 | Individualized engineering exercise not yet issued by the instructor (`challenge.md`). | user | OPEN |
| B3 | Always-on host (needed live by 13:55 PKT) for the 10-day replay: needs a cloud account created by the user (Claude cannot create accounts). | user | OPEN |
| B4 | GitHub invitations sent to both the instructor and the TA; Slack workspace invitations sent to both. Acceptance pending (it may happen after the freeze and does not block it). | user / instructor | INVITES SENT, ACCEPTANCE PENDING |
| B5 | `make` is not installed on the Windows laptop (no winget/choco). `make` runs inside the app image and CI instead. | - | WORKAROUND |
| B6 | `challenge.md` holds a placeholder until the exercise text is pasted; it is not invented. | user | OPEN |
