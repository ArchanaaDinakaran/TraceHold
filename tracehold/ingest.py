"""Statement ingestion: format detection, parsing, reconciliation, chain of custody.

Every file is SHA-256 hashed on arrival and every action goes into a
hash-chained, append-only audit log (each entry carries the hash of the previous
entry, so any edit to history breaks the chain and `AuditLog.verify()` fails).
"""
from __future__ import annotations

import csv
import getpass
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from . import generic, settings
from .banks import COLUMNS, parse_narration, read_row


# ---------------------------------------------------------------- audit log
class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)

    def _last_hash(self) -> str:
        last = "GENESIS"
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    last = json.loads(line)["entry_hash"]
        return last

    def append(self, action: str, details: dict, actor: str | None = None) -> dict:
        entry = {"ts": datetime.now().isoformat(timespec="seconds"),
                 "actor": actor or getpass.getuser(), "action": action, "details": details,
                 "prev_hash": self._last_hash()}
        entry["entry_hash"] = hashlib.sha256(json.dumps(entry, sort_keys=True, default=str).encode()).hexdigest()
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")
        return entry

    def verify(self) -> tuple[bool, int]:
        prev, n = "GENESIS", 0
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                e = json.loads(line)
                h = e.pop("entry_hash")
                if e["prev_hash"] != prev:
                    return False, n
                if hashlib.sha256(json.dumps(e, sort_keys=True, default=str).encode()).hexdigest() != h:
                    return False, n
                prev, n = h, n + 1
        return True, n

    def entries(self) -> list[dict]:
        with open(self.path, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- parsing
@dataclass
class Statement:
    path: str
    sha256: str
    bank: str
    account: str
    holder: str
    open_date: datetime | None
    period: str
    opening_balance: float
    rows: pd.DataFrame
    recon: dict = field(default_factory=dict)
    date_only: bool = False          # statement has dates without times (order within a day = row order)
    fmt: str = ""                    # layout used: demo bank code, saved format name, or "auto"
    ifsc: str | None = None


def detect_format(lines: list[list[str]]) -> tuple[str, int]:
    for i, row in enumerate(lines):
        clean = [c.strip() for c in row]
        for bank, cols in COLUMNS.items():
            if clean[: len(cols)] == cols:
                return bank, i
    raise ValueError("Unknown statement format: no known header row found. Add a column mapping for this bank.")


SUPPORTED = (".csv", ".xlsx", ".pdf")
# How each bank writes the date in its first date column (used to normalise Excel date cells).
EXCEL_DATE_FMT = {"KAVR": "%d/%m/%Y %H:%M:%S", "VAIG": "%d/%m/%y %H:%M:%S", "PALR": "%Y-%m-%d %H:%M:%S",
                  "TAMR": "%d-%b-%Y"}


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v).strip()


def _lines_csv(path: Path) -> list[list[str]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.reader(f))


def _lines_xlsx(path: Path) -> list[list[str]]:
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    raw = [list(r) for r in ws.iter_rows(values_only=True)]
    wb.close()
    str_rows = [[_cell(v) if not isinstance(v, datetime) else v for v in r] for r in raw]
    try:
        bank, hdr = detect_format([[c if isinstance(c, str) else "" for c in r] for r in str_rows])
        fmt_for = lambda i, v: v.strftime(EXCEL_DATE_FMT[bank]) if i > hdr else v.strftime("%d/%m/%Y")  # noqa: E731
    except ValueError:                       # a real bank's layout: keep the time only when there is one
        fmt_for = lambda i, v: v.strftime("%d/%m/%Y %H:%M:%S" if (v.hour, v.minute, v.second) != (0, 0, 0)  # noqa: E731
                                          else "%d/%m/%Y")
    out = []
    for i, r in enumerate(str_rows):
        row = []
        for v in r:
            if isinstance(v, datetime):
                v = fmt_for(i, v)
            row.append(v)
        while row and row[-1] == "":
            row.pop()
        out.append(row)
    return out




def _lines_pdf(path: Path) -> list[list[str]]:
    """'Key: Value' text lines above the table (account details), then the table rows from every page.
    Ruled tables are read first; statements without ruling lines are read by text alignment."""
    import pdfplumber
    lines: list[list[str]] = []
    rows: list[list[str]] = []
    with pdfplumber.open(path) as pdf:
        limit = settings.get()["ingest"]["max_pdf_pages"]
        if len(pdf.pages) > limit:
            raise ValueError(f"PDF has {len(pdf.pages)} pages; the limit is {limit}.")
        for line in (pdf.pages[0].extract_text() or "").splitlines():
            if ":" in line:
                key, val = line.split(":", 1)
                lines.append([key.strip(), val.strip()])
            elif line.strip():
                lines.append([line.strip()])
        for strategy in (None, {"vertical_strategy": "text", "horizontal_strategy": "text"}):
            for page in pdf.pages:
                for table in (page.extract_tables() if strategy is None else page.extract_tables(strategy)):
                    for r in table:
                        rows.append(["" if c is None else str(c) for c in r])
            if _has_header(rows):
                break
            rows = []
    if not rows:
        raise ValueError("No transaction table found in this PDF. Scanned/image PDFs need OCR first "
                         "(run OCR, export to Excel/CSV, then upload).")
    # Wrapped cells: the demo banks' layouts break inside tokens (join with nothing); real statements
    # wrap between words (join with a space).
    demo = any(_is_demo_header([c.replace("\n", "").strip() for c in r]) for r in rows)
    rows = [[c.replace("\n", "" if demo else " ").strip() for c in r] for r in rows]
    # keep only the first header row: banks repeat it on every page
    out, header = [], None
    for r in rows:
        if _is_header(r):
            if header is None:
                header = r
                out.append(r)
            continue
        out.append(r)
    return lines + out


def _is_demo_header(cells: list[str]) -> bool:
    return any(cells[: len(cols)] == cols for cols in COLUMNS.values())


def _is_header(cells: list[str]) -> bool:
    cells = [c.replace("\n", " ").strip() for c in cells]
    return _is_demo_header(cells) or generic._complete(generic.roles_of(cells))


def _has_header(rows: list[list[str]]) -> bool:
    return any(_is_header(r) for r in rows)


def read_lines(path: Path) -> list[list[str]]:
    suf = path.suffix.lower()
    if suf == ".xlsx":
        return _lines_xlsx(path)
    if suf == ".pdf":
        return _lines_pdf(path)
    if suf == ".csv":
        return _lines_csv(path)
    raise ValueError(f"Unsupported file type {suf}. Upload CSV, Excel (.xlsx) or PDF bank statements.")


def parse_statement(path: str | Path, formats: list[dict] | None = None) -> Statement:
    """Parse one statement. Layouts are tried in this order: the demo banks, the column
    mappings officers saved (`formats`), then automatic detection by column meaning."""
    path = Path(path)
    lines = read_lines(path)
    try:
        bank, hdr = detect_format(lines)
    except ValueError:
        return _parse_generic(path, lines, formats or [])
    try:
        return _parse_demo(path, lines, bank, hdr)
    except (ValueError, KeyError, IndexError):
        # Same column names as a demo bank (they were modelled on real layouts) but not its date or
        # narration style: a real statement. Read it generically.
        return _parse_generic(path, lines, formats or [])


def _parse_demo(path: Path, lines: list[list], bank: str, hdr: int) -> Statement:
    meta = {r[0].strip(): r[1].strip() for r in lines[:hdr] if len(r) >= 2}
    cols = [c.strip() for c in lines[hdr]]
    recs = []
    for i, r in enumerate(lines[hdr + 1:]):
        if not any(str(c).strip() for c in r):
            continue
        row = dict(zip(cols, r))
        base = read_row(bank, row)
        nar = parse_narration(bank, base["narration"])
        col_ref = (base["ref"] or "").strip() or None
        nar_ref = nar.pop("ref_in_narr")
        refs = [x for x in (col_ref, nar_ref) if x]
        ref = max(refs, key=len) if refs else None
        recs.append({
            "row_no": i, "ts": base["ts"],
            "direction": "D" if base["debit"] > 0 else "C",
            "amount": round(base["debit"] or base["credit"], 2),
            "balance": round(base["balance"], 2),
            "narration": base["narration"], "ref": ref, **nar,
        })
    df = pd.DataFrame(recs)
    acct = meta.get("Account Number", path.stem.split("_")[-1])
    od = meta.get("Account Open Date")
    st = Statement(path=str(path), sha256=sha256_file(path), bank=bank, account=acct,
                   holder=meta.get("Account Holder", ""),
                   open_date=datetime.strptime(od, "%d/%m/%Y") if od else None,
                   period=meta.get("Statement Period", ""),
                   opening_balance=float(meta.get("Opening Balance", "0").replace(",", "")), rows=df, fmt=bank)
    st.recon = reconcile(st)
    return st


def _parse_generic(path: Path, lines: list[list], formats: list[dict]) -> Statement:
    fmt, found = None, None
    for f in formats:
        try:
            found, fmt = generic.find_header(lines, f), f
            break
        except ValueError:
            continue
    hdr, roles = found or generic.find_header(lines)
    meta = generic.header_meta(lines[:hdr])
    base = generic.parse_rows(lines, hdr, roles, (fmt or {}).get("date_format"))
    if not base:
        raise ValueError("The transaction table is empty.")
    recs = []
    for i, b in enumerate(base):
        nar = generic.parse_narration(b["narration"])
        # The RRN / UTR printed in the narration is what both banks share; a bank's own reference
        # column often holds an internal number instead. Use the narration's when there is one.
        ref = nar.pop("ref_in_narr") or generic.clean_ref(b["ref"])
        recs.append({"row_no": i, "ts": b["ts"], "direction": "D" if b["debit"] > 0 else "C",
                     "amount": round(b["debit"] or b["credit"], 2), "balance": round(b["balance"], 2),
                     "narration": b["narration"], "ref": ref,
                     "date_only": b["date_only"], "cp_acct_strict": False, **nar})
    df = pd.DataFrame(recs)
    acct = meta.get("Account Number")
    if not acct:
        digits = re.findall(r"\d{6,20}", path.stem)
        if not digits:
            raise ValueError("Account number not found in the statement header or the file name. "
                             "Rename the file to include the account number, e.g. SBIN_12345678901.csv.")
        acct = digits[-1]
    first = df.iloc[0]
    opening = meta.get("Opening Balance")
    if opening is None:                      # not printed: work back from the first row
        opening = first.balance + (first.amount if first.direction == "D" else -first.amount)
    st = Statement(path=str(path), sha256=sha256_file(path), bank=generic.bank_code(meta, fmt), account=acct,
                   holder=meta.get("Account Holder", ""), open_date=meta.get("Account Open Date"),
                   period=meta.get("Statement Period", ""), opening_balance=round(float(opening), 2), rows=df,
                   date_only=bool(df.date_only.all()), fmt=(fmt or {}).get("name", "auto"), ifsc=meta.get("IFSC"))
    st.recon = reconcile(st)
    return st


def reconcile(st: Statement) -> dict:
    """Row-by-row and summary balance check. Proves the parser read amounts correctly."""
    bal = st.opening_balance
    bad = []
    for r in st.rows.itertuples():
        bal = round(bal - r.amount if r.direction == "D" else bal + r.amount, 2)
        if abs(bal - r.balance) > 0.011:
            bad.append(int(r.row_no))
            bal = r.balance
    d = st.rows.loc[st.rows.direction == "D", "amount"].sum() if len(st.rows) else 0.0
    c = st.rows.loc[st.rows.direction == "C", "amount"].sum() if len(st.rows) else 0.0
    closing = st.rows.balance.iloc[-1] if len(st.rows) else st.opening_balance
    summary_ok = abs(st.opening_balance + c - d - closing) < 0.02
    return {"rows": int(len(st.rows)), "row_mismatches": bad, "total_debits": round(float(d), 2),
            "total_credits": round(float(c), 2), "closing_balance": float(closing),
            "passed": summary_ok and not bad}


# ---------------------------------------------------------------- case load
def load_statements(paths, audit: AuditLog | None = None, actor: str | None = None,
                    formats: list[dict] | None = None) -> tuple[dict, pd.DataFrame]:
    """Parse a set of statement files. Returns ({account: Statement}, normalized txns DataFrame)."""
    stmts: dict[str, Statement] = {}
    frames = []
    for p in sorted(Path(x) for x in paths):
        st = parse_statement(p, formats)
        if audit:
            audit.append("INGEST", {"file": p.name, "sha256": st.sha256, "bank": st.bank,
                                    "account": st.account, "rows": st.recon["rows"],
                                    "reconciliation_passed": st.recon["passed"]}, actor)
        stmts[st.account] = st
        df = st.rows.copy()
        df.insert(0, "account", st.account)
        df.insert(1, "bank", st.bank)
        df["source_file"] = p.name
        df["file_sha256"] = st.sha256
        frames.append(df)
    txns = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if len(txns):
        if "date_only" not in txns:
            txns["date_only"] = False
        txns["date_only"] = txns["date_only"].astype("boolean").fillna(False).astype(bool)
        txns["uid"] = txns["account"] + ":" + txns["row_no"].astype(str)
    return stmts, txns


def statement_files(*dirs) -> list[Path]:
    out = []
    for d in dirs:
        out += sorted(p for p in Path(d).glob("*") if p.suffix.lower() in SUPPORTED)
    return out
