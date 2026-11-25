# TraceHold — recovery-first money-mule investigation (PS-06 prototype)

Police get bank statements from several banks after a cyber-fraud complaint. TraceHold turns them into:

- **A lien plan**: the exact, traceable amount of each victim's money held in each account, under four tracing rules (FIFO, proportional, LIBR, taint-first) with a min–max band, ranked by how likely the money is to still be there when the hold lands.
- **Prospective holds** for accounts the money has already passed through (the SOP's first-layer rule).
- **A minimum-cost cut**: the cheapest set of accounts whose holds block every observed route to cash-out. Protected businesses are priced so the cut avoids them.
- **Next statements to request**: where the trail leaves the data, ranked by victim money sent, with s.94 BNSS request drafts.
- **A delay-cost curve** showing what every hour of delay costs, per case.
- **Multi-victim apportionment**, explainable mule scores, draft notices, a BSA s.63 certificate data sheet, and a PDF case report with a hash-chained audit log.

Everything runs on **synthetic data** from four fictional banks with different statement formats.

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

## Put it online (free, Streamlit Community Cloud)

1. Create a free account at github.com and a new repository (private is fine), e.g. `tracehold`.
2. Upload the contents of this folder to it (GitHub → **Add file → Upload files**, drag everything except `.venv`), then **Commit**.
3. Go to share.streamlit.io, sign in with GitHub, click **Create app**, pick the repository, branch `main`, main file `app.py`. Under **Advanced settings** choose Python 3.12.
4. Optional but recommended for anything beyond a demo: in **Advanced settings → Secrets**, paste your own accounts using `.streamlit/secrets.toml.example` as the template. The demo accounts then disappear.
5. Click **Deploy**. You get a link like `https://<name>.streamlit.app` that opens on any laptop or phone.

Free-hosting limits: the app goes to sleep after a period without visitors (the next visit wakes it in about a minute), and saved cases are wiped when the app restarts or redeploys. That is fine for a demo; persistent storage is part of Level 2.

## Level 2 backend API (in progress)

The production version is being built as a separate backend (FastAPI) and frontend (React). **M1, the backend API, is done**; the Streamlit app above keeps working meanwhile.

- **Run:** Windows `run_api.bat`, macOS/Linux `./run_api.sh`. Then open http://localhost:8000/docs to try every endpoint in the browser (click **Authorize**, sign in as `officer` / `tracehold-demo`).
- **Accounts (demo mode):** `officer`, `officer2` (another station, cannot see officer's cases), `supervisor` (sees all cases, can add officers), `admin` (can add supervisors, deactivate users). Password `tracehold-demo` for all.
- **Database:** SQLite by default (`data/server/`); set `DATABASE_URL` for PostgreSQL. Uploaded statements are stored byte-for-byte; every action goes into a hash-chained audit table.
- **Production settings:** `TRACEHOLD_SECRET_KEY` (required: fixed random string), `TRACEHOLD_DEMO_MODE=0`, `TRACEHOLD_ADMIN_USER` / `TRACEHOLD_ADMIN_PASSWORD`, `TRACEHOLD_CORS_ORIGINS`, `TRACEHOLD_MAX_UPLOAD_MB`.

| Area | Endpoints |
|---|---|
| Auth & users | `POST /api/auth/login`, `GET /api/auth/me`, `POST /api/auth/change-password`, `GET/POST /api/users`, `POST /api/users/{id}/deactivate` |
| Cases | `GET/POST /api/cases`, `GET/PATCH /api/cases/{id}`, `POST /api/cases/demo`, `POST /api/cases/{id}/demo-batch2` |
| Statements | `POST/GET /api/cases/{id}/statements`, `GET …/{file}/download`, `GET …/{file}/debits`, `DELETE …/{file}` |
| Complaints | `GET/POST /api/cases/{id}/complaints`, `DELETE …/{complaint}` |
| Analysis | `GET /api/cases/{id}/timeline`, `/evidence`, `/plan`, `/graph`, `/delay-curves`, `/detections`, `/accounts/{account}/rows` (plan views take `as_of=latest\|golden\|ISO`, `rule`, `delay`) |
| Reports & audit | `POST /api/cases/{id}/reports`, `GET …/reports/{rid}/{file}`, `GET …/notices/{rid}`, `GET /api/cases/{id}/audit` |

Rules the API enforces: officers see only their own cases (others get 404, so a case's existence isn't revealed); a statement must parse and is rejected if the same account is already in the case; a complaint's NCRP acknowledgement number must be 14 digits; a case that isn't ready returns 409 with the reason.

## Command line

```bash
pip install -r requirements.txt
python scripts/run_demo.py      # generates data, runs both investigation rounds, writes output/
python -m pytest -q tests backend/tests   # 27 tests: engine, PDF/Excel parsing, Streamlit app, API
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
  -> ingest.py    format detection, parsing, row-by-row reconciliation, SHA-256, hash-chained audit log
  -> resolve.py   cross-bank matching (ref no. / ref suffix / amount+time) -> aliases (VPA, masked a/c -> account)
  -> trace.py     time-ordered replay; FIFO, proportional, LIBR (clean-first, max claim), taint-first (min claim)
  -> detect.py    behavioural features + plain-English reasons; business/nodal guard; evaluation
  -> plan.py      liens, prospective holds, min-cost vertex cut (Edmonds-Karp), next requests, delay curve
  -> report.py    PDF, charts, notices, CSV/JSON
```

## Guarantees checked by tests

- Every statement reconciles (opening + credits − debits = each row's balance).
- Every row read back from PDF and Excel statements equals the true ledger row.
- Cross-bank matching against ground truth: 100% of transfers found, 0 false pairs.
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

## Known limits / next steps

1. ~~Streamlit UI~~, ~~login + saved cases~~, ~~PDF and Excel statements~~: done.
2. Scanned (image) PDF statements need OCR; real bank layouts need a column-mapping screen.
3. External benchmarks (SAML-D, IBM AMLworld) for the detector.
4. Entity resolution from name/phone when there is no matching pair (currently only via matched pairs).
5. Statements with date-only timestamps (ordering then relies on row order and pair matching).
6. Cross-case linking across rings (ring 2 data is generated and ready in `data/statements/ring2_all`).
