from __future__ import annotations

from dataclasses import dataclass

from app.domain.invoice import Invoice


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    field: str
    message: str


def validate_invoice(invoice: Invoice) -> list[ValidationIssue]:
    """Kiểm tra nhẹ ở giai đoạn 1; các trường vẫn được phép lưu nháp."""
    issues: list[ValidationIssue] = []
    if invoice.status == "completed" and not invoice.document_number.strip():
        issues.append(ValidationIssue("document_number", "Hồ sơ hoàn tất cần có số chứng từ."))
    if invoice.tax_code and not invoice.tax_code.replace("-", "").isdigit():
        issues.append(ValidationIssue("tax_code", "Mã số thuế chỉ nên gồm chữ số và dấu gạch ngang."))
    return issues
