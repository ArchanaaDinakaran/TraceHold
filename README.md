# TraceHold — recovery-first money-mule investigation (PS-06 prototype)

Police get bank statements from several banks after a cyber-fraud complaint. TraceHold turns them into:

- **A lien plan**: the exact, traceable amount of each victim's money held in each account, under four tracing rules (FIFO, proportional, LIBR, taint-first) with a min–max band, ranked by how likely the money is to still be there when the hold lands.
- **Prospective holds** for accounts the money has already passed through (the SOP's first-layer rule).
- **A minimum-cost cut**: the cheapest set of accounts whose holds block every observed route to cash-out. Protected businesses are priced so the cut avoids them.
- **Next statements to request**: where the trail leaves the data, ranked by victim money sent, with s.94 BNSS request drafts.
- **A delay-cost curve** showing what every hour of delay costs, per case.
- **Multi-victim apportionment**, explainable mule scores, draft notices, a BSA s.63 certificate data sheet, and a PDF case report with a hash-chained audit log.

**Real bank statements.** Statements are read by the *meaning* of their columns (date, narration, reference,
debit/credit or amount + Dr/Cr, balance), not by hard-coded layouts, in CSV, Excel or text PDF. Unusual layouts
are mapped once and saved. Every statement is reconciled row by row (opening + credits − debits = balance), which
proves the read. Cross-bank links use the RRN/UTR both banks print; links matched only on amount and time are
flagged for an officer to confirm or reject, and failed/reversed payments are netted out.

**Hold amounts come only from traced money.** The mule-risk score ranks accounts for attention; it never sets a
hold. Every lien amount traces back to specific rows in specific statement files.

The demo runs on **synthetic data** from four fictional banks. Tests also cover hand-written statements in
layouts modelled on SBI, HDFC and ICICI exports.

## Demo video and project report

- `docs/demo/TraceHold_demo.mp4`: narrated walkthrough (6.5 min, burned-in subtitles; `.srt` alongside).
  Rebuild it with the scripts in `video/`.
- `docs/TraceHold_report.pdf`: technical project report with the PS-06 compliance assessment.

## Run the app on your computer

**Windows:** install Python 3.12 or 3.13 (tick "Add python.exe to PATH"), then double-click `run.bat`. The first run installs dependencies (a few minutes); after that it opens http://localhost:8501.
**macOS/Linux:** `./run.sh`

Sign in with a demo account (shown on the login page):

| Username | Password | Can see |
|---|---|---|
| `officer` | `tracehold-demo` | their own cases |
| `supervisor` | `tracehold-demo` | all cases |

Then either click **Create demo case**, or work a real case:

1. **New case:** title and police station.
2. **Case & evidence → Add bank statements:** CSV, Excel (.xlsx) or PDF, any mix of the supported banks. Each file is checked (balances reconciled), SHA-256 fingerprinted and logged.
3. **Record a complaint:** pick the victim's account, tick the fraudulent payments in their statement, add the NCRP acknowledgement number and complaint time. A complaint JSON can be uploaded instead.
4. The analysis appears. When banks reply to the s.94 requests, add their statements to the same case and the trail extends.

Cases, files and each case's audit log are saved (SQLite + one folder per case under `data/app/`).

| Tab | What it shows |
|---|---|
| Case & evidence | Statements (bank, account, rows, reconciled ✅, SHA-256), complaints and how many fraud payments were found; add statements / complaints; remove a file (logged) |
| Money trail | Interactive graph of victim money (hover for details); replay with the *Situation as of* slider; switch tracing rule |
| Mule risk | Scores with plain-English reasons; open any account's statement |
| Hold plan | Ranked amount-only holds with range across rules and chance the money is still there; details expander; fewest accounts to block every route; prospective holds; split between victims |
| Delay cost | % of each victim's loss still recoverable vs hours of delay (hover for values) |
| Next requests & documents | Accounts to request next; demo button "requested statements arrive"; PDF report, draft notices, CSV downloads |
| Audit log | Hash-chained log and verification |

![Money trail](docs/2_money_trail.png)
![Hold plan](docs/3_hold_plan.png)
![Delay cost](docs/4_delay_cost.png)

## Put the demo online (free, Streamlit Community Cloud)

> **Demo only.** Never upload real case data to Streamlit Community Cloud. For real use, deploy the API on a
> server you control: see [Deploy for real use](#deploy-for-real-use).

1. Create a free account at github.com and a new repository (private is fine), e.g. `tracehold`.
2. Upload the contents of this folder to it (GitHub → **Add file → Upload files**, drag everything except `.venv`), then **Commit**.
3. Go to share.streamlit.io, sign in with GitHub, click **Create app**, pick the repository, branch `main`, main file `app.py`. Under **Advanced settings** choose Python 3.12.
4. Optional but recommended for anything beyond a demo: in **Advanced settings → Secrets**, paste your own accounts using `.streamlit/secrets.toml.example` as the template. The demo accounts then disappear.
5. Click **Deploy**. You get a link like `https://<name>.streamlit.app` that opens on any laptop or phone.

Free-hosting limits: the app goes to sleep after a period without visitors (the next visit wakes it in about a minute), and saved cases are wiped when the app restarts or redeploys. That is fine for a demo; persistent storage is part of Level 2.

## Backend API

FastAPI backend: the version for real deployment. Run locally (demo mode): Windows `run_api.bat`, macOS/Linux
`./run_api.sh`, then open http://localhost:8000/docs (click **Authorize**, sign in as `officer` / `tracehold-demo`).

- **Demo mode is off by default.** `TRACEHOLD_DEMO_MODE=1` (set by the run scripts) creates `officer`, `officer2`
  (another station), `supervisor` (state level, sees all stations) and `admin` with the public password
  `tracehold-demo`. Without demo mode the server refuses to start unless `TRACEHOLD_SECRET_KEY` (32+ characters)
  is set, and demo cases are disabled.
- **Roles.** Officers see their own cases; a supervisor with a station sees that station's cases, one without a
  station sees all; admins manage users and statement formats but cannot read case evidence. Other people's
  cases return 404, so a case's existence is not revealed.
- **Sign-in.** PBKDF2-SHA256 (600k rounds), 12+ character passwords with letters and digits, lockout after
  5 failed attempts (15 min), tokens revoked on password change or deactivation.
- **Evidence.** Uploads are streamed with a hard size limit, Excel zip bombs are refused, parsing runs off the
  event loop. Statements are stored byte-for-byte and never deleted: "remove" takes a file out of the analysis,
  keeps it downloadable and logs who did it. `.gitattributes` keeps git from rewriting evidence files.
- **Audit.** Hash-chained per case, written in the same transaction as the action, UTC timestamps, chain head
  signed with the server key (HMAC). Each analysed version of a case is logged once (`ANALYSE`).
- **Reports.** PDF, CSVs (protected against formula injection), draft notices and `manifest.json`: engine version,
  settings, SHA-256 of every input and output, link decisions and the audit head, so the result can be reproduced
  and checked.
- **Database:** SQLite by default (`data/server/`); `DATABASE_URL` for PostgreSQL.

| Area | Endpoints |
|---|---|
| Auth & users | `POST /api/auth/login`, `GET /api/auth/me`, `POST /api/auth/change-password`, `GET/POST /api/users`, `POST /api/users/{id}/deactivate` |
| Cases | `GET/POST /api/cases`, `GET/PATCH /api/cases/{id}`, `POST /api/cases/demo`, `POST /api/cases/{id}/demo-batch2` (demo mode only) |
| Statements | `POST/GET /api/cases/{id}/statements`, `GET …/{file}/download`, `GET …/{file}/debits`, `DELETE …/{file}` (soft) |
| Statement formats | `POST /api/formats/preview` (read a file without adding it: recognised columns, reconciliation), `GET/POST /api/formats` |
| Complaints | `GET/POST /api/cases/{id}/complaints`, `DELETE …/{complaint}` (soft) |
| Analysis | `GET /api/cases/{id}/timeline`, `/evidence`, `/plan`, `/graph`, `/delay-curves`, `/detections`, `/accounts/{account}/rows` (plan views take `as_of=latest\|golden\|ISO`, `rule`, `delay`) |
| Link review | `GET /api/cases/{id}/links?needs_review=true`, `POST /api/cases/{id}/links/decisions` (`confirmed` / `rejected` / `undo`) |
| Reports & audit | `POST /api/cases/{id}/reports`, `GET …/reports/{rid}/{file}`, `GET …/notices/{rid}`, `GET /api/cases/{id}/audit` |

## Deploy for real use

`deploy/docker-compose.yml` runs PostgreSQL, the API and an HTTPS proxy (Caddy) on one server, fully offline
once built: a station, district or state data-centre machine.

```bash
cp deploy/.env.example deploy/.env      # set every value; never commit deploy/.env
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```

Back up the `pgdata` and `evidence` volumes. Before real case data goes in: a security audit (CERT-In empanelled
auditor), a DPDP Act review, disk encryption on the server, and legal review of the notice templates.

- **Schema migrations:** the server applies Alembic migrations (`backend/migrations/`) at start-up, so upgrading
  keeps existing data. A database created before migrations existed is recognised and upgraded in place.
  To run them by hand: `alembic upgrade head`.
- **Two-factor sign-in:** any user can turn on an authenticator-app code (`POST /api/auth/2fa/setup`, then
  `/api/auth/2fa/enable`). Set `TRACEHOLD_REQUIRE_2FA=supervisor,admin` to make it mandatory for those roles;
  until they enrol, their session can only reach their own account pages. Codes are RFC 6238 TOTP, checked with
  a one-step clock tolerance, and a used code cannot be replayed. An admin can reset a lost phone.
- **Every threshold has a reason:** `docs/SETTINGS.md` (generated from `tracehold/settings.py`) lists each value,
  why it has that value, and whether it comes from law, payment-system behaviour, or judgement to recalibrate.

## Command line

```bash
pip install -r requirements-server.txt
python scripts/run_demo.py      # generates data, runs both investigation rounds, writes output/
python -m pytest -q          # engine, real bank layouts, Goa replica, settings, PDF/Excel parsing, app, API, 2FA
```

Outputs land in `output/round1_golden_hour/` and `output/round2_full_trail/`, each containing `case_report.pdf`, CSVs, charts and `notices/`.

## The demo story (seed 7)

| | Round 1: golden hour | Round 2: full trail |
|---|---|---|
| Statements | victims + layers 1–2 (12 files) | + layers 3, collectors, jeweller, nodal (20 files) |
| As of | first complaint + 30 min | end of statements |
| Victim money moved | ₹7.05 L (2 cases so far) | ₹13.45 L (3 cases) |
| Holdable now | ₹1.72 L in 9 accounts | ₹1.64 L in 17 accounts |
| Top action | **one hold on a slow mule = ₹1.33 L, 95% of expected recovery** | 3-account cut blocks every route from 15 holders; protected jeweller/nodal ranked last (amount-only) |
| Next requests | 6 UPI IDs, which are exactly the round-2 accounts | none left |

Delay cost (share of loss still recoverable, full data):

| Hours after first fraud | 1 | 3 | 6 | 12 | 24 |
|---|---|---|---|---|---|
| CASE-01 | 100% | 79% | 34% | 24% | 11% |
| CASE-02 | 96% | 66% | 66% | 50% | 18% |
| CASE-03 | 98% | 91% | 63% | 63% | 49% |

Detector on all 1,566 synthetic accounts (24 mules):

| Method | Precision | Recall | F1 |
|---|---|---|---|
| Explainable rules | 1.00 | 0.83 | 0.91 |
| Isolation Forest | 0.42 | 0.42 | 0.42 |
| Random forest (CV, same generator) | 1.00 | 0.96 | 0.98 |

The protected nodal and jeweller accounts are never flagged. These results come from planted patterns, and **say nothing about real-world accuracy**. The random forest's score is optimistic by construction. Next step: test on SAML-D / IBM AMLworld.

## Pipeline

```
statements (4 bank formats; CSV, Excel, PDF)
  -> ingest.py    demo formats, saved formats, or generic.py (columns by meaning, Indian dates/amounts,
                  wrapped narrations, RRN/UTR/UPI ID/IFSC from narrations); row-by-row reconciliation, SHA-256
  -> resolve.py   reversal netting; cross-bank matching (RRN/UTR, ref suffix, amount+time per payment mode,
                  same day for date-only rows) with ambiguity flags and officer decisions -> aliases
  -> trace.py     time-ordered replay; FIFO, proportional, LIBR (clean-first, max claim), taint-first (min claim)
  -> detect.py    behavioural features + plain-English reasons; business/nodal guard; evaluation
  -> plan.py      liens, prospective holds, min-cost vertex cut (Edmonds-Karp), next requests, delay curve
  -> report.py    PDF, charts, notices, CSV/JSON
```

## Guarantees checked by tests

- Every statement reconciles (opening + credits − debits = each row's balance).
- Every row read back from PDF and Excel statements equals the true ledger row.
- Cross-bank matching against ground truth: 100% of transfers found, 0 false pairs.
- The generic reader (no bank-specific code) reads every demo statement exactly like the dedicated parsers and
  gives the same 160 links and the same hold plan.
- SBI-, HDFC- and ICICI-style statements: parse, reconcile, infer a missing opening balance, net a failed UPI
  reversal, and link across banks by RRN even when the two banks post the payment on different days.
- Amount-and-time-only matches with an equally good alternative are flagged for review, not guessed.
- API: production refuses to start without a secret; demo accounts and cases exist only in demo mode; station
  scoping; login lockout; token revocation; upload size and zip-bomb limits; soft delete keeps evidence
  downloadable; audit tampering is detected; rejecting a link removes the hold that depended on it.
- The app: login (wrong password rejected), demo case, second batch, documents, audit, saved case list, supervisor sees officer cases.
- Victim money is conserved under every rule: held + cashed out + left our data = money moved (gap < ₹1).
- Held taint never exceeds the account balance. LIBR never refills from later clean deposits.
- Editing any audit-log entry breaks the hash chain.
- The cut avoids protected businesses, and picks a chokepoint over many holders when that is cheaper.

## Design decisions to know

- **Amount-only liens, never account freezes.** This follows the 2025–26 High Court rulings on s.106 vs s.107 BNSS and the MHA SOP of 02.01.2026. Protected accounts (merchants, nodal pools) carry an explicit "do not debit-freeze" action.
- **The hold amount uses one selected rule (default proportional); the band shows all four.** Where the minimum is ₹0, the hold is marked as contested.
- **The cut uses holding cost as node capacity, not money.** Routes are those observed in the statements (from suspected mules, or carrying victim money). It blocks known routes; it can't predict new ones.
- **Notices are drafts.** Formats must be checked against the SOP's own templates and local practice.
- **Holds rest on traced money, never on the mule score.** A low score adds a note ("verify the holder's role");
  it does not hide an account that received victim money.
- **The software proposes, the officer decides.** Uncertain links are listed with the evidence for them; decisions
  are audited and recorded in every report's manifest.

## Known limits / next steps

1. **Validate on real statements.** The generic reader is tested on hand-written samples of common layouts; collect
   anonymised real exports (team members' own statements are a legal source of layouts) and add them as tests.
2. Scanned (image) PDFs need OCR before upload. Reconciliation will flag OCR mistakes row by row.
3. `tracehold/reference/banks_india.json` lists only well-known UPI handles: complete it from NPCI's published
   list (NPCI's page renders in the browser only, so it could not be read automatically).
4. Rows with dates only: order within a day follows the row order; the tracing band does not yet cover other orders.
5. External benchmarks (SAML-D, IBM AMLworld) for the mule-ranking helper.
6. Encryption of stored files at application level, a React front end for the API.
7. Integration with NCRP / CFCFRMS (I4C) exports, and a pilot with a cyber-crime cell running alongside its normal work.
