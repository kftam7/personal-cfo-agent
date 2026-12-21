"""Write the sample Haidilao receipt PDF used by the Phase 1 demo."""

from pathlib import Path

from reportlab.lib.pagesizes import A5
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "samples" / "2026-11" / "receipt_haidilao.pdf"


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    pdf = canvas.Canvas(str(OUT), pagesize=A5)
    pdf.setFont("Times-Bold", 16)
    pdf.drawString(40, 520, "HAIDILAO HOT POT")
    pdf.setFont("Times-Roman", 12)
    lines = [
        "Merchant: Haidilao TST",
        "Date: 2026-11-07 19:42",
        "Table: 18",
        "Total: HKD 428.00",
        "Payment: Hang Seng Credit Card",
        "Thank you",
    ]
    y = 480
    for line in lines:
        pdf.drawString(40, y, line)
        y -= 24
    pdf.save()
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
