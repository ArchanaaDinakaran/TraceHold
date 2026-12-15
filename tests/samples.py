"""Hand-written sample statements modelled on common Indian bank export layouts (for tests)."""
import csv
import json
from pathlib import Path

VICTIM, MULE1, MULE2 = "00000031234567890", "50100123456789", "001501234567"
RRN1, RRN_FAIL, ICIC_RRN = "629312345678", "629300000001", "629398765432"


def _csv(path: Path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)
    return path


def three_banks(tmp_path: Path):
    """Victim (SBI-style) -> mule 1 (HDFC-style) -> mule 2 (ICICI-style) -> ATM, plus a failed UPI
    payment and its reversal. Returns ([statement paths], complaint path)."""
    # SBI-style: header block, date-only "20 Oct 2026" dates, no opening balance printed (inferred),
    # a UPI payment that failed and was reversed, then the fraud payment.
    sbi = _csv(tmp_path / f"SBIN_{VICTIM}.csv", [
        ["Account Name", ": ASHA VICTIM"], ["Account Number", f": {VICTIM}"], ["IFSC Code", ": SBIN0001234"],
        ["Statement From", ": 01 Oct 2026 to 31 Oct 2026"], [],
        ["Txn Date", "Value Date", "Description", "Ref No./Cheque No.", "Debit", "Credit", "Balance"],
        ["20 Oct 2026", "20 Oct 2026", f"TO TRANSFER-UPI/DR/{RRN_FAIL}/MULE ONE/HDFC/muleone@okhdfcbank/Pay",
         f"TRANSFER TO {RRN_FAIL}", "25,000.00", "", "75,000.00"],
        ["20 Oct 2026", "20 Oct 2026", f"BY TRANSFER-UPI/REV/{RRN_FAIL}/MULE ONE/FAILED", "", "", "25,000.00",
         "1,00,000.00"],
        ["20 Oct 2026", "20 Oct 2026", f"TO TRANSFER-UPI/DR/{RRN1}/MULE ONE/HDFC/muleone@okhdfcbank/Pay",
         f"TRANSFER TO {RRN1}", "25,000.00", "", "75,000.00"],
        ["22 Oct 2026", "22 Oct 2026", "ATM WDL ATM CASH 1234 CHENNAI", "", "2,000.00", "", "73,000.00"],
    ])
    # HDFC-style: dd/mm/yy dates, separate withdrawal/deposit columns, a zero-padded reference column.
    # The incoming payment is POSTED A DAY LATER than the victim's bank shows it.
    hdfc = _csv(tmp_path / f"HDFC_{MULE1}.csv", [
        ["HDFC BANK Ltd."], ["Account Name : MULE ONE"], [f"Account No : {MULE1}"], ["IFSC : HDFC0000123"],
        ["Opening Balance : 1,000.00"], [],
        ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"],
        ["21/10/26", f"UPI-ASHA VICTIM-asha@oksbi-SBIN0001234-{RRN1}-PAY", f"0000{RRN1}", "21/10/26", "",
         "25000.00", "26000.00"],
        ["21/10/26", f"IMPS-{ICIC_RRN}-MULE TWO-ICIC0000456-XXXXXXXX4567", f"0000{ICIC_RRN}", "21/10/26", "24000.00", "",
         "2000.00"],
    ])
    # ICICI-style: serial-number column, "(INR )" headers, timestamps present.
    icici = _csv(tmp_path / f"ICIC_{MULE2}.csv", [
        ["Account Number", MULE2], ["Customer Name", "MULE TWO"], ["IFSC", "ICIC0000456"], [],
        ["S No.", "Value Date", "Transaction Date", "Cheque Number", "Transaction Remarks",
         "Withdrawal Amount (INR )", "Deposit Amount (INR )", "Balance (INR )"],
        ["1", "21/10/2026", "21/10/2026 11:02:10", "-", f"MMT/IMPS/{ICIC_RRN}/MULE ONE/HDFC0000123", "0.00",
         "24,000.00", "24,500.00"],
        ["2", "21/10/2026", "21/10/2026 13:40:00", "-", "ATM/CASH WDL/ATM-S1AN0420/CHENNAI", "20,000.00", "0.00",
         "4,500.00"],
    ])
    complaint = tmp_path / "CASE-01.json"
    complaint.write_text(json.dumps({"case_id": "CASE-01", "victim_account": VICTIM,
                                     "complaint_ts": "2026-10-20T18:00:00",
                                     "fraud_transactions": [{"ref": RRN1, "amount": 25000.0,
                                                             "ts": "2026-10-20T00:00:00"}]}), encoding="utf-8")
    return [sbi, hdfc, icici], complaint
