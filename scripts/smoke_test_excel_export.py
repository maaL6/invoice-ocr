from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import sys

from openpyxl import load_workbook


REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.logging_config import configure_logging  # noqa: E402
from app.services.invoice_excel_export import (  # noqa: E402
    InvoiceExcelExportService,
    InvoiceExportMetadata,
    InvoiceExportRow,
)


def main() -> int:
    template = REPO_ROOT / "data" / "template xuất kho.xlsx"
    output_dir = REPO_ROOT / "outputs" / "smoke"
    output_dir.mkdir(parents=True, exist_ok=True)
    configure_logging()

    output = InvoiceExcelExportService().export(
        template,
        output_dir / "xlsx-export-smoke.xlsx",
        [
            InvoiceExportRow(
                document_date="09.08.2026",
                product_name="Sản phẩm smoke test A",
                unit="Hộp",
                quantity=Decimal("2"),
                unit_price=Decimal("12500"),
                amount=Decimal("25000"),
                note="Ảnh 1",
            ),
            InvoiceExportRow(
                document_date="",
                product_name="Sản phẩm smoke test B",
                unit="Cái",
                quantity=Decimal("3"),
                unit_price=Decimal("5000"),
                amount=Decimal("15000"),
            ),
        ],
        InvoiceExportMetadata(
            company_name="Công ty smoke test",
            company_address="Hà Nội",
            tax_id="MST: 0101234567",
            created_date="09.08.2026",
        ),
    )

    workbook = load_workbook(output, data_only=False, keep_links=True)
    sheet = workbook[workbook.sheetnames[0]]
    assert sheet["A6"].value == "CÔNG TY SMOKE TEST"
    assert sheet["C8"].value == "0101234567"
    assert sheet["B11"].value == "Sản phẩm smoke test A"
    assert sheet["F11"].value == "=D11*E11"
    assert sheet["F13"].value == "=SUM(F11:F12)"
    assert sheet["F14"].value == "=F13*8%"
    assert sheet["F15"].value == "=SUM(F13:F14)"
    assert sheet.page_setup.paperSize == 9
    assert sheet.page_setup.orientation == "portrait"
    assert workbook.calculation.fullCalcOnLoad is True
    workbook.close()
    print(f"Smoke test OK: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
