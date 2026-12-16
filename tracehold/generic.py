"""Reading real bank statements whose layout is not hard-coded.

Indian bank statements differ in column names, date formats and narration styles, but they
almost all carry the same information: a date (sometimes with time), a narration, a
reference (cheque / UTR / RRN), either separate debit and credit columns or one amount
with a Dr/Cr marker, and a running balance. This module:

1. finds the header row by the MEANING of its column names (guess_role),
2. or uses a column mapping an officer saved for that layout (a "format"),
3. parses dates in the common Indian formats, with or without time,
4. joins multi-line narrations (common in PDF exports),
5. extracts counterparty identifiers from the narration: UPI ID, 12-digit RRN,
   NEFT/RTGS UTR, IFSC, masked account number.

The row-by-row balance reconciliation in ingest.py then proves the parse: any row whose
amount does not explain the change in balance is flagged for the officer to check, which
also catches OCR or extraction errors.
"""
from __future__ import annotations

import re
from datetime import datetime

from .banks import IFSC_RE, bank_of_ifsc

# ------------------------------------------------------------------ column roles
ROLES = ("date", "value_date", "time", "narration", "ref", "debit", "credit", "amount", "drcr", "balance")


def _norm(h) -> str:
    n = re.sub(r"[^a-z/ ]", " ", str(h or "").lower())
    return " ".join(n.split())


def guess_role(header) -> str | None:
    """Map a column header to its meaning. Order matters: 'Debit/Credit' is a marker column,
    'Withdrawal Amount (INR)' is a debit column, 'Value Dt' is not the transaction date."""
    n = _norm(header)
    if not n:
        return None
    words = set(re.split(r"[ /]", n))
    if "balance" in n:
        return "balance"
    if n in ("dr/cr", "cr/dr", "type", "txn type", "transaction type", "dr cr", "cr dr") or \
            ("dr" in words and "cr" in words) or ("debit" in words and "credit" in words):
        return "drcr"
    if "withdraw" in n or n.startswith("debit") or n in ("dr", "dr amount", "debits", "paid out"):
        return "debit"
    if "deposit" in n or n.startswith("credit") or n in ("cr", "cr amount", "credits", "paid in"):
        return "credit"
    if "value" in words and ("date" in words or "dt" in words):
        return "value_date"
    if "time" in words and "date" not in words:
        return "time"
    if "date" in words or n in ("dt", "txn dt", "tran dt"):
        return "date"
    if any(k in n for k in ("narration", "description", "particular", "remark", "details")):
        return "narration"
    if any(k in n for k in ("ref", "chq", "cheque", "utr", "instrument", "transaction id", "tran id", "txn id")):
        return "ref"
    if "amount" in words or n in ("amt", "txn amount"):
        return "amount"
    return None


def _complete(roles: dict) -> bool:
    has_amounts = ("debit" in roles and "credit" in roles) or "amount" in roles
    return "date" in roles and "balance" in roles and "narration" in roles and has_amounts


def roles_of(row) -> dict:
    """{role: column index} for a candidate header row (first column wins for each role)."""
    out = {}
    for i, c in enumerate(row):
        r = guess_role(c)
        if r and r not in out:
            out[r] = i
    return out


def find_header(lines: list[list], fmt: dict | None = None, max_scan: int | None = None) -> tuple[int, dict]:
    """Return (header row index, {role: column index})."""
    if max_scan is None:
        from . import settings
        max_scan = settings.get()["ingest"]["header_scan_rows"]
    for i, row in enumerate(lines[:max_scan] if fmt is None else lines):
        cells = [_norm(c) for c in row]
        if fmt:
            want = {role: _norm(h) for role, h in fmt["columns"].items()}
            if all(h in cells for h in want.values()):
                return i, {role: cells.index(h) for role, h in want.items()}
            continue
        roles = roles_of(row)
        if _complete(roles):
            return i, roles
    if fmt:
        raise ValueError(f"This file does not match the saved format '{fmt.get('name')}'.")
    raise ValueError("Could not find the transaction table: no header row with date, narration, amount and "
                     "balance columns. Map the columns for this bank once (statement format) and upload again.")


# ------------------------------------------------------------------ values
DATE_FORMATS = (
    "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y %I:%M:%S %p", "%d/%m/%Y %I:%M %p", "%d/%m/%Y",
    "%d/%m/%y %H:%M:%S", "%d/%m/%y %H:%M", "%d/%m/%y",
    "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d-%m-%Y", "%d-%m-%y %H:%M:%S", "%d-%m-%y",
    "%d.%m.%Y %H:%M:%S", "%d.%m.%Y", "%d.%m.%y",
    "%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y", "%d-%b-%y", "%d %b %Y %H:%M:%S", "%d %b %Y", "%d %b %y",
    "%d-%B-%Y", "%d %B %Y", "%b %d, %Y", "%d/%b/%Y", "%d/%b/%y",
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d",
)
_HAS_TIME = re.compile(r"\d{1,2}:\d{2}")


def parse_date(s, fmt: str | None = None) -> tuple[datetime, bool] | None:
    """(datetime, has_time) or None. Day-first, as Indian statements are."""
    if isinstance(s, datetime):
        return s, (s.hour, s.minute, s.second) != (0, 0, 0)
    s = " ".join(str(s or "").replace("\n", " ").split())
    if not s:
        return None
    for f in ((fmt,) if fmt else DATE_FORMATS):
        try:
            d = datetime.strptime(s, f)
            return d, bool(_HAS_TIME.search(s))
        except ValueError:
            continue
    return None


def parse_time(s) -> tuple[int, int, int] | None:
    m = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?", str(s or ""))
    if not m:
        return None
    h, mi, se = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    if m.group(4):
        h = h % 12 + (12 if m.group(4).lower() == "pm" else 0)
    return h, mi, se


def money(s) -> tuple[float, str]:
    """(value, 'DR'|'CR'|'') from '1,23,456.78', '1,234.00 Cr', '(500.00)', 'Rs. 50', '-200'."""
    if s is None:
        return 0.0, ""
    if isinstance(s, (int, float)):
        return float(s), ""
    t = str(s).strip().upper().replace(",", "").replace("₹", "").replace("INR", "").replace("RS.", "").strip()
    side = ""
    m = re.search(r"\s*\b(CR|DR)\.?$", t)
    if m:
        side, t = m.group(1), t[: m.start()].strip()
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()").strip()
    if t in ("", "-", "NAN", "NONE", "NIL"):
        return 0.0, side
    v = float(t)
    return (-v if neg else v), side


# ------------------------------------------------------------------ narration
RRN_RE = re.compile(r"(?<![0-9A-Za-z])(\d{12})(?!\d)")
UTR_RE = re.compile(r"\b([A-Z]{4}[A-Z0-9]?\d{10,20})\b")
VPA_RE = re.compile(r"([A-Za-z0-9._]{2,})@([A-Za-z][A-Za-z0-9]{1,})")
MASK_RE = re.compile(r"[Xx*]{2,}\s?(\d{3,6})(?!\d)")
ACCT_RE = re.compile(r"(?<!\d)(\d{9,18})(?!\d)")
_KW = {"UPI", "IMPS", "NEFT", "RTGS", "DR", "CR", "P2A", "P2P", "P2M", "TRF", "TRANSFER", "PAYMENT", "TO", "FROM",
       "BY", "MOB", "INB", "MB", "NA", "IB", "FT", "REF", "NO", "INWARD", "OUTWARD", "SENT", "RECEIVED", "PAID",
       "COLLECT", "PAY", "REQ", "VIA", "ATM", "POS", "ACH", "NACH", "ECS", "BANK", "LTD", "INDIA"}


def _cp_name(text: str) -> str | None:
    for tok in re.split(r"[/\-:|]", text):
        t = " ".join(tok.split())
        if len(re.sub(r"[^A-Za-z]", "", t)) >= 3 and re.fullmatch(r"[A-Za-z .&']+", t) and \
                not set(t.upper().split()) <= _KW and "@" not in t:
            return t.upper()
    return None


def parse_narration(text) -> dict:
    s = " ".join(str(text or "").split())
    up = s.upper()
    out = {"mode": "OTHER", "cp_vpa": None, "cp_acct": None, "cp_acct_last4": None, "cp_name": None,
           "ref_in_narr": None, "atm_id": None, "city": None, "cp_ifsc": None}
    vpa = VPA_RE.search(s)
    rrn = RRN_RE.search(s)
    if re.search(r"\b(ATM|ATW|NWD|CASH\s*WDL|CASH\s*WITHDRAWAL)\b", up):
        out["mode"] = "ATM"
        m = re.search(r"\b(ATM|ATW|NWD)[\s/\-]*([A-Z0-9]{4,})", up)
        out["atm_id"] = m.group(2) if m else None
        return out
    if re.search(r"\b(CHGS?|CHARGES?|CHRG|FEES?|GST|SMS\s*ALERT)\b", up) and not vpa and not rrn:
        out["mode"] = "CHG"
        return out
    for mode in ("UPI", "IMPS", "NEFT", "RTGS"):
        if re.search(rf"\b{mode}\b", up) or (mode == "UPI" and vpa):
            out["mode"] = mode
            break
    else:
        if re.search(r"\b(POS|ECOM|PURCHASE)\b", up):
            out["mode"] = "POS"
        elif re.search(r"\b(CASH\s*DEP|CASH\s*DEPOSIT|BY\s*CASH)\b", up):
            out["mode"] = "CASH"
        elif re.search(r"\b(NACH|ACH|ECS)\b", up):
            out["mode"] = "NACH"
        elif re.search(r"\b(CHQ|CHEQUE|CLG|CLEARING)\b", up):
            out["mode"] = "CHQ"
    if vpa:
        out["cp_vpa"] = f"{vpa.group(1)}@{vpa.group(2)}".lower()
    if out["mode"] in ("NEFT", "RTGS"):
        m = UTR_RE.search(up)
        out["ref_in_narr"] = m.group(1) if m else (rrn.group(1) if rrn else None)
    elif rrn:
        out["ref_in_narr"] = rrn.group(1)
    elif out["mode"] in ("UPI", "IMPS"):
        tail = re.search(r"(?<!\d)(\d{6,11})\s*$", s)       # some banks print only the RRN's last digits
        out["ref_in_narr"] = tail.group(1) if tail else None
    ifsc = IFSC_RE.search(up)
    if ifsc:
        out["cp_ifsc"] = ifsc.group(0)
    mask = MASK_RE.search(s)
    if mask:
        out["cp_acct_last4"] = mask.group(1)[-4:]
    elif out["mode"] in ("IMPS", "NEFT", "RTGS"):
        for m in ACCT_RE.finditer(s):
            num = m.group(1)
            # a 12-digit RRN, or a 10-digit mobile number, is not an account number
            if num != out["ref_in_narr"] and not (len(num) == 10 and num[0] in "6789"):
                out["cp_acct"] = num
                break
    out["cp_name"] = _cp_name(re.sub(VPA_RE, " ", s))
    return out


REVERSAL_RE = re.compile(r"\b(?:REV|REVERSAL|REVERSED|RVSL|RET|RETURN|RETURNED|REFUND|REFUNDED|FAILED|FAIL|DECLINED)\b",
                         re.IGNORECASE)


# ------------------------------------------------------------------ metadata
def header_meta(lines: list[list]) -> dict:
    """Account number, holder, IFSC, opening balance, open date and period from the lines above the table."""
    text = "\n".join(" : ".join(str(c) for c in r if str(c).strip()) for r in lines)
    meta = {}
    m = re.search(r"(?:account|a/c|ac)\s*(?:number|no\.?|num|#)?\s*[:\-]?\s*(?::\s*)?([0-9]{6,20})\b", text, re.I)
    if m:
        meta["Account Number"] = m.group(1)
    m = re.search(r"(?:account\s*holder|account\s*name|customer\s*name|name\s*of\s*customer|^name)[\s:\-]+(.+)",
                  text, re.I | re.M)
    if m:
        meta["Account Holder"] = m.group(1).split(" : ")[0].strip(" :-")
    m = IFSC_RE.search(text.upper())
    if m:
        meta["IFSC"] = m.group(0)
    m = re.search(r"opening\s*balance\s*[:\-]?\s*(?::\s*)?(?:rs\.?|inr|₹)?\s*(\(?-?[\d,]+(?:\.\d+)?\)?\s*(?:cr|dr)?)",
                  text, re.I)
    if m:
        v, side = money(m.group(1))
        meta["Opening Balance"] = -v if side == "DR" else v
    m = re.search(r"(?:account\s*)?open(?:ing)?\s*date\s*[:\-]\s*(?::\s*)?([0-9A-Za-z/\-. ]{6,12})", text, re.I)
    if m:
        d = parse_date(m.group(1).strip())
        if d:
            meta["Account Open Date"] = d[0]
    m = re.search(r"(?:statement\s*)?period\s*[:\-]?\s*(?::\s*)?(.+)", text, re.I)
    if m:
        meta["Statement Period"] = m.group(1).split("\n")[0].strip()
    return meta


# ------------------------------------------------------------------ rows
def parse_rows(lines: list[list], hdr: int, roles: dict, date_format: str | None = None) -> list[dict]:
    """Canonical rows (ts, debit, credit, balance, narration, ref, date_only) from the table under `hdr`."""
    header = [_norm(c) for c in lines[hdr]]
    recs: list[dict] = []
    prev_bal = None

    def cell(row, role):
        i = roles.get(role)
        return row[i] if i is not None and i < len(row) else ""

    for row in lines[hdr + 1:]:
        if not any(str(c).strip() for c in row):
            continue
        if [_norm(c) for c in row] == header:
            continue                                    # header repeated on the next PDF page
        d = parse_date(cell(row, "date"), date_format)
        if d is None:
            extra = str(cell(row, "narration") or "").strip()
            no_amounts = not any(str(cell(row, r) or "").strip() for r in ("debit", "credit", "amount"))
            if recs and extra and no_amounts:
                recs[-1]["narration"] += " " + extra    # narration wrapped onto the next line
            continue                                    # totals, 'opening balance' lines, footers
        ts, has_time = d
        if not has_time and "time" in roles:
            t = parse_time(cell(row, "time"))
            if t:
                ts, has_time = ts.replace(hour=t[0], minute=t[1], second=t[2]), True
        try:
            bal, bside = money(cell(row, "balance"))
            bal = -abs(bal) if bside == "DR" else bal
            if "debit" in roles and "credit" in roles:
                debit, credit = abs(money(cell(row, "debit"))[0]), abs(money(cell(row, "credit"))[0])
            else:
                amt, side = money(cell(row, "amount"))
                marker = str(cell(row, "drcr") or side).strip().upper()
                if marker.startswith("D") or marker == "WITHDRAWAL":
                    debit, credit = abs(amt), 0.0
                elif marker.startswith("C") or marker == "DEPOSIT":
                    debit, credit = 0.0, abs(amt)
                elif amt < 0:
                    debit, credit = -amt, 0.0
                elif prev_bal is not None:              # no marker at all: the balance change decides
                    debit, credit = (amt, 0.0) if bal < prev_bal else (0.0, amt)
                else:
                    raise ValueError("cannot tell debit from credit")
        except ValueError as e:
            raise ValueError(f"Row {len(recs) + 1} ({' | '.join(str(c) for c in row)[:120]}): {e}") from e
        if debit == 0 and credit == 0:
            continue
        prev_bal = bal
        recs.append({"ts": ts, "date_only": not has_time, "debit": debit, "credit": credit, "balance": bal,
                     "narration": " ".join(str(cell(row, "narration") or "").split()),
                     "ref": str(cell(row, "ref") or "").strip() or None})
    return recs


_REF_TOKEN = re.compile(r"[A-Za-z0-9]*\d[A-Za-z0-9]*")


def clean_ref(v) -> str | None:
    """A reference column may hold free text ('TRANSFER TO 4897690162095'): keep the reference token."""
    toks = [t for t in _REF_TOKEN.findall(str(v or "")) if len(t) >= 6]
    return max(toks, key=len) if toks else None


def bank_code(meta: dict, fmt: dict | None) -> str:
    if fmt and fmt.get("bank"):
        return fmt["bank"]
    return bank_of_ifsc(meta.get("IFSC")) or "UNK"
