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
| `DATASET_PATH` | `/data/all_stocks_5yr.csv` | `/data/nvda.csv` (README value), multi-ticker file as `AUX_DATASET_PATH=/data/all_stocks_5yr.csv` | README's table gives `/data/nvda.csv` and defines a six-column NVDA file. The user supplied a multi-ticker file and asked to use it in full; it is used as auxiliary training data only. |

(Sections D1 onwards are filled in as each decision is made and measured.)
