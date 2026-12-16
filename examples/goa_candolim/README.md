# Goa case replica: Candolim "banker panel" mule ring

**This is synthetic test data, not real case data.** No real victim, account or bank statement is used.
It copies the operating pattern publicly reported for the Mumbai Crime Branch raid on a Candolim villa
(Casa De Nicole, 4 Aug 2026), scaled down so it runs on a laptop.

## What is in this folder

| Folder | What it is | Upload to the app? |
|---|---|---|
| `statements/round1_first_requests/` | 100 statements: the 40 victims + first two mule layers | Yes, first |
| `statements/round2_follow_up/` | 36 statements: layer 3 + collector accounts (what TraceHold asks for next) | Yes, second |
| `statements/decoys_legitimate/` | 72 statements of real-looking shops, a payment pool and busy individuals | Optional, tests false alarms |
| `complaints/` | 40 complaints (10 digital arrest, 14 APK, 16 WhatsApp DP) | Yes |
| `answer_key/` | Ground truth: which accounts are mules, every transaction, every case | **No. Use it only to check results** |

Statements come in three formats on purpose (CSV, Excel, PDF), as different banks send them.

## Test it in the app

1. Start the app (`run.bat`) and sign in with the demo officer account shown on the sign-in page.
2. Create a new case, for example "Goa replica: Candolim ring".
3. Add bank statements: select **all files** in `statements/round1_first_requests/`, then "Add to case".
4. Complaint: open the "Upload complaint file (JSON)" tab, select **all 40 files** in `complaints/`, then "Add complaint files".
5. Open the case. It opens at the golden hour of the *first* complaint; press **Latest** to see the full picture.
6. Check "Requests & documents": it should ask for the round-2 accounts. Upload `statements/round2_follow_up/`.
7. Optional: upload `statements/decoys_legitimate/` and confirm none of those accounts is flagged high risk.
8. Compare "Mule risk" with `answer_key/accounts.csv` (column `is_mule`).

## Test it from the command line

From the project folder:

```
python scripts/run_goa_case.py                  # loads this folder's files, scores against answer_key/, writes PDF reports
python -m pytest -q tests/test_goa_case.py      # the same checks as automated tests
python scripts/test_candolim.py                 # optional: rebuilds a fresh replica from the generator (scenarios/candolim.py)
```

## Results (verified 16 Dec 2026 on the committed files)

| Check | Result |
|---|---|
| Fraud payments matched to statements | 71 / 71 |
| Statements that reconcile | 209 / 209 |
| HIGH-risk accounts that are really mules (precision) | 100% (84 flagged) |
| Mules flagged HIGH (recall) | 87.5% of 96; the rest show as MEDIUM |
| Mules wrongly protected as businesses | 0 |
| Legitimate decoys (73) | 0 HIGH, 1 MEDIUM, 62 protected as real businesses |
| Round-1 statements -> next-request list | covers all 36 round-2 accounts |
| Conservation gap (money in = held + cashed out + left our data) | under Rs 1 |
| Load + analyse 209 statements (48,895 rows) | about 40 s on a laptop |

Rebuild the data with `python scripts/build_goa_example.py` (same seed, same files). Victims pay round
sums, as people do when told to "transfer 2 lakh"; complaint numbers follow the NCRP format (state code first).

The share of each complaint's money still in accounts we hold statements for depends on how fast the replica's mules move
money, which is an assumption. Use it to show the *shape* of the delay cost, not as a forecast for the real case.

## What is reported fact vs. my assumption

From public reporting (the420.in; Free Press Journal; UNI):
- Raid on Casa De Nicole, Candolim, 4 Aug 2026; 12 arrested; trail first found in a July raid in Mumbai.
- About Rs 900 crore through thousands of mule accounts; linked to at least 186 cybercrime cases;
  about Rs 120 crore frozen across 7,500 accounts.
- "Banker Panel" software split money across many accounts at once, faster than banks froze accounts.
- Cash out by ATM and angadia couriers to Dubai; investigators also probing crypto channels.
- A handler allegedly paid up to Rs 70,000 per Mumbai current account opened; 3% commission on volumes.
- Digital arrest, WhatsApp DP and APK frauds and USDT conversion are from the Free Press Journal report
  of the Goa villa raid (it names Calangute and Rs 500 crore; the420 names Candolim and Rs 900 crore).
  These are probably the same operation reported differently; this is not confirmed.

My assumptions (not reported):
- Current accounts were **aged** and had a **trading history** before use. The reports only say accounts
  were opened and paid for; I made them aged to test the hardest version of the trick.
- Network shape (3 networks, 4 layers, 96 accounts), timings, amounts and how late each fraud type is reported.

## Limits

- 136 statements, not 7,500. Speed at real scale is not tested yet.
- Cash handed to angadia couriers and crypto leave the banking system; TraceHold marks them as cashed out
  and cannot follow them further.
