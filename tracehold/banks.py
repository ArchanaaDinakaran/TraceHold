"""Fictional bank formats.

Each bank exports statements in its own CSV layout, date format and narration
style. The generator writes these formats and the ingest layer has to parse them,
so the parser is tested against the same messiness real statements have.
All banks, names and handles here are fictional.
"""
from __future__ import annotations

import re
from datetime import datetime

BANKS = {
    "KAVR": {"name": "Kaveri Bank", "code": "3101", "handle": "kaveri"},
    "VAIG": {"name": "Vaigai Bank", "code": "5202", "handle": "vaigai"},
    "PALR": {"name": "Palar Bank", "code": "6303", "handle": "palar"},
    "TAMR": {"name": "Tamira Bank", "code": "7404", "handle": "tamira"},
}
CODE_TO_BANK = {v["code"]: k for k, v in BANKS.items()}
HANDLE_TO_BANK = {v["handle"]: k for k, v in BANKS.items()}

# Counterparties that mean "money has left the banking system" (cash-out sinks).
# In a real deployment this list comes from investigators / I4C intelligence.
SINK_VPAS = {
    "coinvault.pay@palar": "CRYPTO",
    "bitnest.in@kaveri": "CRYPTO",
    "quikwallet.load@vaigai": "WALLET",
    "paywala.topup@tamira": "WALLET",
}


def bank_of_account(acct: str) -> str | None:
    """Only the fictional demo banks encode the bank in the account number. Real Indian account
    numbers do not: for real statements the bank comes from the IFSC (see bank_of_ifsc)."""
    return CODE_TO_BANK.get(str(acct)[:4])


def bank_of_vpa(vpa: str) -> str | None:
    if not vpa or "@" not in vpa:
        return None
    handle = vpa.split("@")[-1].lower()
    return HANDLE_TO_BANK.get(handle) or UPI_HANDLES.get(handle)


# --------------------------------------------------------------------------
# Real banks. The IFSC's first four letters identify the bank. This list covers the
# banks that receive most mule traffic; unknown prefixes still work (shown as the code).
# --------------------------------------------------------------------------
IFSC_BANKS = {
    "SBIN": "State Bank of India", "HDFC": "HDFC Bank", "ICIC": "ICICI Bank", "UTIB": "Axis Bank",
    "PUNB": "Punjab National Bank", "BARB": "Bank of Baroda", "KKBK": "Kotak Mahindra Bank",
    "CNRB": "Canara Bank", "UBIN": "Union Bank of India", "IDIB": "Indian Bank", "IOBA": "Indian Overseas Bank",
    "BKID": "Bank of India", "MAHB": "Bank of Maharashtra", "CBIN": "Central Bank of India", "UCBA": "UCO Bank",
    "PSIB": "Punjab & Sind Bank", "INDB": "IndusInd Bank", "YESB": "Yes Bank", "IDFB": "IDFC First Bank",
    "FDRL": "Federal Bank", "RATN": "RBL Bank", "KVBL": "Karur Vysya Bank", "TMBL": "Tamilnad Mercantile Bank",
    "CIUB": "City Union Bank", "SIBL": "South Indian Bank", "KARB": "Karnataka Bank", "BDBL": "Bandhan Bank",
    "AUBL": "AU Small Finance Bank", "ESFB": "Equitas Small Finance Bank", "UJVN": "Ujjivan Small Finance Bank",
    "DBSS": "DBS Bank India", "JAKA": "Jammu & Kashmir Bank", "DLXB": "Dhanlaxmi Bank", "CSBK": "CSB Bank",
    "IBKL": "IDBI Bank", "PYTM": "Paytm Payments Bank", "AIRP": "Airtel Payments Bank",
    "IPOS": "India Post Payments Bank", "FINO": "Fino Payments Bank", "JIOP": "Jio Payments Bank",
}
IFSC_RE = re.compile(r"\b([A-Z]{4})0([A-Z0-9]{6})\b")

# UPI handle -> IFSC bank code of the bank behind it. Third-party app handles (e.g. @ybl) are
# issued by a partner bank; this maps to that bank, which is the one to send the s.94 request to.
# Only well-known handles are listed here. Before go-live, complete it from NPCI's published
# list of UPI handles; an unknown handle just means the bank shows as "to be identified".
UPI_HANDLES = {
    "sbi": "SBIN", "oksbi": "SBIN", "hdfcbank": "HDFC", "okhdfcbank": "HDFC", "icici": "ICIC",
    "okicici": "ICIC", "axisbank": "UTIB", "okaxis": "UTIB", "axl": "UTIB", "ybl": "YESB", "ibl": "ICIC",
    "paytm": "PYTM", "ptyes": "YESB", "ptaxis": "UTIB", "pthdfc": "HDFC", "ptsbi": "SBIN", "apl": "UTIB",
    "yapl": "YESB", "kotak": "KKBK", "pnb": "PUNB", "barodampay": "BARB", "yesbank": "YESB",
    "idfcfirst": "IDFB", "federal": "FDRL", "fbl": "FDRL", "airtel": "AIRP", "freecharge": "UTIB",
}


def bank_of_ifsc(ifsc: str | None) -> str | None:
    if not ifsc:
        return None
    m = IFSC_RE.search(str(ifsc).upper())
    return m.group(1) if m else None


def bank_name(code: str | None, default: str = "Bank to be identified") -> str:
    """Display name for a bank code: demo bank code, IFSC prefix, or the code itself."""
    if not code:
        return default
    if code in BANKS:
        return BANKS[code]["name"]
    return IFSC_BANKS.get(code, code)


# --------------------------------------------------------------------------
# Header columns per bank. Used both to write and to detect the format.
# --------------------------------------------------------------------------
COLUMNS = {
    "KAVR": ["Txn Date", "Value Date", "Description", "Ref No./Cheque No.", "Debit", "Credit", "Balance"],
    "VAIG": ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"],
    "PALR": ["Transaction Date", "Particulars", "Amount", "Dr/Cr", "Balance"],
    "TAMR": ["Posting Date", "Txn Time", "Remarks", "Debit", "Credit", "Running Balance"],
}


def fmt_money_plain(x: float) -> str:
    return f"{x:.2f}" if x else ""


def fmt_money_indian(x: float) -> str:
    """12,34,567.89 style (Indian digit grouping)."""
    neg = x < 0
    x = abs(x)
    whole, frac = f"{x:.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if neg else "") + whole + "." + frac


def parse_money(s) -> float:
    if s is None:
        return 0.0
    s = str(s).strip().replace(",", "")
    s = re.sub(r"\s*(Cr|Dr|CR|DR)$", "", s)
    return float(s) if s not in ("", "nan", "-") else 0.0


# --------------------------------------------------------------------------
# Narration builders (writer side). `t` is a dict describing one statement row
# from the owner's perspective.
#   t: direction 'D'/'C', mode 'UPI'|'IMPS'|'NEFT'|'ATM'|'CHG', ref,
#      cp_name, cp_vpa, cp_acct, cp_bank, atm_id, city, note
# --------------------------------------------------------------------------

def narration(bank: str, t: dict) -> str:
    m, d = t["mode"], t["direction"]
    name = (t.get("cp_name") or "").upper()
    if m == "ATM":
        return {
            "KAVR": f"ATM WDL/{t['atm_id']}/{t['city'].upper()}",
            "VAIG": f"NWD-{t['atm_id']}-{t['city'].upper()}",
            "PALR": f"CASH WITHDRAWAL ATM {t['atm_id']}",
            "TAMR": f"ATM CASH {t['atm_id']} {t['city'].upper()}",
        }[bank]
    if m == "CHG":
        return {"KAVR": "SMS CHARGES", "VAIG": "SMS CHGS", "PALR": "CHRG/SMS", "TAMR": "SMS ALERT CHG"}[bank]
    if m == "UPI":
        vpa = t["cp_vpa"]
        if bank == "KAVR":
            return f"UPI/{'DR' if d == 'D' else 'CR'}/{t['ref']}/{name[:12]}/{t.get('cp_bank') or 'NA'}/{vpa}"
        if bank == "VAIG":
            return f"UPI-{name[:20]}-{vpa}-{t['ref']}-{t.get('note') or 'PAYMENT'}"
        if bank == "PALR":
            return f"TRF/UPI/{t['ref'][-6:]}/{vpa}"
        return f"UPI {'DR' if d == 'D' else 'CR'} {t['ref']} {name[:15]} {vpa}"
    if m == "IMPS":
        acct = t["cp_acct"]
        if bank == "KAVR":
            return f"IMPS/P2A/{t['ref']}/{acct}/{name[:15]}"
        if bank == "VAIG":  # Vaigai masks counterparty account numbers
            return f"IMPS-{t['ref']}-{name[:15]}-{BANKS.get(t.get('cp_bank'), {}).get('name', 'OTHER').upper()}-XXXXXXXX{acct[-4:]}"
        if bank == "PALR":
            return f"IMPS/{acct}/{t['ref'][-6:]}"
        return f"IMPS {'DR' if d == 'D' else 'CR'} {t['ref']} {name[:15]} {acct}"
    if m == "NEFT":
        return {
            "KAVR": f"NEFT/{t['ref']}/{name[:20]}",
            "VAIG": f"NEFT CR-{name[:20]}-{t['ref']}",
            "PALR": f"NEFT/{name[:20]}/{t['ref'][-6:]}",
            "TAMR": f"NEFT {'DR' if d == 'D' else 'CR'} {t['ref']} {name[:20]}",
        }[bank]
    raise ValueError(m)


# --------------------------------------------------------------------------
# Narration parsers (reader side). Return extracted counterparty identifiers.
# --------------------------------------------------------------------------
VPA_RE = re.compile(r"([A-Za-z0-9._]+@[A-Za-z]+)")


def parse_narration(bank: str, text: str) -> dict:
    s = str(text)
    out = {"mode": "OTHER", "cp_vpa": None, "cp_acct": None, "cp_acct_last4": None,
           "cp_name": None, "ref_in_narr": None, "atm_id": None, "city": None}
    up = s.upper()
    if "ATM" in up or up.startswith("NWD-"):
        out["mode"] = "ATM"
        m = re.search(r"(ATM-[A-Z]{3}-\d{4})", up)
        out["atm_id"] = m.group(1) if m else None
        return out
    if "CHG" in up or "CHARGES" in up or "CHRG" in up:
        out["mode"] = "CHG"
        return out
    if "UPI" in up:
        out["mode"] = "UPI"
        m = VPA_RE.search(s)
        out["cp_vpa"] = m.group(1).lower() if m else None
        if bank == "KAVR":
            p = s.split("/")
            out["ref_in_narr"], out["cp_name"] = p[2], p[3]
        elif bank == "VAIG":
            p = s.split("-")
            out["cp_name"] = p[1]
            m = re.search(r"-(\d{12})-", s)
            out["ref_in_narr"] = m.group(1) if m else None
        elif bank == "PALR":
            out["ref_in_narr"] = s.split("/")[2]
        else:
            p = s.split(" ")
            out["ref_in_narr"] = p[2]
            out["cp_name"] = " ".join(p[3:-1])
        return out
    if "IMPS" in up:
        out["mode"] = "IMPS"
        if bank == "KAVR":
            p = s.split("/")
            out["ref_in_narr"], out["cp_acct"], out["cp_name"] = p[2], p[3], p[4]
        elif bank == "VAIG":
            p = s.split("-")
            out["ref_in_narr"], out["cp_name"] = p[1], p[2]
            out["cp_acct_last4"] = p[-1][-4:]
        elif bank == "PALR":
            p = s.split("/")
            out["cp_acct"], out["ref_in_narr"] = p[1], p[2]
        else:
            p = s.split(" ")
            out["ref_in_narr"], out["cp_acct"] = p[2], p[-1]
            out["cp_name"] = " ".join(p[3:-1])
        return out
    if "NEFT" in up:
        out["mode"] = "NEFT"
        if bank == "KAVR":
            p = s.split("/")
            out["ref_in_narr"], out["cp_name"] = p[1], p[2]
        elif bank == "VAIG":
            p = s.split("-")
            out["cp_name"], out["ref_in_narr"] = p[1], p[2]
        elif bank == "PALR":
            p = s.split("/")
            out["cp_name"], out["ref_in_narr"] = p[1], p[2]
        else:
            p = s.split(" ")
            out["ref_in_narr"] = p[2]
            out["cp_name"] = " ".join(p[3:])
        return out
    return out


# --------------------------------------------------------------------------
# Row writers / readers: convert between statement rows and canonical values.
# --------------------------------------------------------------------------

def write_row(bank: str, ts: datetime, narr: str, ref: str, debit: float, credit: float, bal: float) -> list:
    if bank == "KAVR":
        return [ts.strftime("%d/%m/%Y %H:%M:%S"), ts.strftime("%d/%m/%Y"), narr, ref,
                fmt_money_plain(debit), fmt_money_plain(credit), f"{bal:.2f}"]
    if bank == "VAIG":
        return [ts.strftime("%d/%m/%y %H:%M:%S"), narr, ref[-10:] if ref else "", ts.strftime("%d/%m/%y"),
                fmt_money_indian(debit) if debit else "", fmt_money_indian(credit) if credit else "",
                fmt_money_indian(bal)]
    if bank == "PALR":
        amt = debit or credit
        return [ts.strftime("%Y-%m-%d %H:%M:%S"), narr, fmt_money_indian(amt), "Dr" if debit else "Cr",
                fmt_money_indian(bal) + " Cr"]
    return [ts.strftime("%d-%b-%Y"), ts.strftime("%H:%M:%S"), narr,
            fmt_money_plain(debit), fmt_money_plain(credit), f"{bal:.2f}"]


def read_row(bank: str, row: dict) -> dict:
    if bank == "KAVR":
        ts = datetime.strptime(row["Txn Date"], "%d/%m/%Y %H:%M:%S")
        return dict(ts=ts, narration=row["Description"], ref=row["Ref No./Cheque No."] or None,
                    debit=parse_money(row["Debit"]), credit=parse_money(row["Credit"]),
                    balance=parse_money(row["Balance"]))
    if bank == "VAIG":
        ts = datetime.strptime(row["Date"], "%d/%m/%y %H:%M:%S")
        return dict(ts=ts, narration=row["Narration"], ref=row["Chq./Ref.No."] or None,
                    debit=parse_money(row["Withdrawal Amt."]), credit=parse_money(row["Deposit Amt."]),
                    balance=parse_money(row["Closing Balance"]))
    if bank == "PALR":
        ts = datetime.strptime(row["Transaction Date"], "%Y-%m-%d %H:%M:%S")
        amt = parse_money(row["Amount"])
        dr = row["Dr/Cr"].strip().upper() == "DR"
        return dict(ts=ts, narration=row["Particulars"], ref=None,
                    debit=amt if dr else 0.0, credit=0.0 if dr else amt,
                    balance=parse_money(row["Balance"]))
    ts = datetime.strptime(f"{row['Posting Date']} {row['Txn Time']}", "%d-%b-%Y %H:%M:%S")
    return dict(ts=ts, narration=row["Remarks"], ref=None,
                debit=parse_money(row["Debit"]), credit=parse_money(row["Credit"]),
                balance=parse_money(row["Running Balance"]))
