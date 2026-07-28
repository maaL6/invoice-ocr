from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QMessageBox,
    QHeaderView,
)

from app.database.repositories import InvoiceRepository
from app.database.product_repository import ProductRepository
from app.domain.invoice import Invoice, InvoiceImage
from app.ocr.api_client import OcrApiClient, OcrRunResult
from app.ocr.settings import OcrRunConfig
from app.services.image_service import ImageService
from app.services.invoice_business_engine import InvoiceBusinessEngine
from app.services.product_matcher import ProductMatcher
from app.services.invoice_excel_export import (
    InvoiceExcelExportService,
    InvoiceExportMetadata,
    InvoiceExportRow,
    next_available_export_path,
)


class _BatchWorker(QObject):
    progress = Signal(int, int, str)
    finished = Signal(list, str)
    error = Signal(str)

    def __init__(
        self,
        invoices: list[Invoice],
        ocr_client: OcrApiClient,
        ocr_config: OcrRunConfig,
        product_matcher: ProductMatcher,
        business_engine: InvoiceBusinessEngine,
        repository: InvoiceRepository,
        image_service: ImageService,
    ):
        super().__init__()
        self._invoices = invoices
        self._ocr_client = ocr_client
        self._ocr_config = ocr_config
        self._product_matcher = product_matcher
        self._business_engine = business_engine
        self._repository = repository
        self._image_service = image_service

    def run(self) -> None:
        self._invoice_groups: dict[str, list[InvoiceExportRow]] = {}
        errors: list[str] = []
        self._errors = errors
        total = sum(
            len(self._repository.list_images(inv.id)) for inv in self._invoices
        )
        done = 0

        for invoice in self._invoices:
            invoice_rows: list[InvoiceExportRow] = []
            images = self._repository.list_images(invoice.id)
            for image in images:
                try:
                    input_path = self._image_service.display_path(image)
                    if not input_path.is_file():
                        errors.append(
                            f"{image.original_name}: không tìm thấy tệp ảnh"
                        )
                        done += 1
                        self.progress.emit(done, total, image.original_name)
                        continue
                    image_bytes = input_path.read_bytes()
                except Exception as exc:
                    errors.append(f"{image.original_name}: {exc}")
                    done += 1
                    self.progress.emit(done, total, image.original_name)
                    continue

                try:
                    result: OcrRunResult = self._ocr_client.run(
                        self._ocr_config.profile,
                        image_bytes,
                        api_key=self._ocr_config.api_key,
                        filename=input_path.name,
                        mime_type="image/jpeg",
                        prompt=self._ocr_config.profile.prompt_text,
                    )
                except Exception as exc:
                    errors.append(f"OCR {image.original_name}: {exc}")
                    done += 1
                    self.progress.emit(done, total, image.original_name)
                    continue

                ocr_rows = result.canonical.rows
                for ocr_row in ocr_rows:
                    match = self._product_matcher.match_rows([ocr_row])[0]
                    audit = self._business_engine.process_item(ocr_row, match)
                    from decimal import Decimal
                    qty = float(audit.quantity) if audit.quantity is not None else 0.0
                    price = float(audit.applied_price) if audit.applied_price is not None else 0.0
                    amt = float(audit.invoice_amount) if audit.invoice_amount is not None else 0.0
                    invoice_rows.append(
                        InvoiceExportRow(
                            document_date=result.canonical.document_date or "",
                            product_name=audit.display_name or ocr_row.description,
                            unit=audit.unit or ocr_row.unit or "",
                            quantity=qty,
                            unit_price=price,
                            amount=amt,
                            note=audit.warning_msg or "",
                        )
                    )
                done += 1
                self.progress.emit(done, total, image.original_name)
            if invoice_rows:
                self._invoice_groups[invoice.id] = invoice_rows

        all_rows = [row for rows in self._invoice_groups.values() for row in rows]
        summary = (
            f"Hoàn tất: {len(all_rows)} dòng từ {len(self._invoices)} hóa đơn"
        )
        if errors:
            summary += f", {len(errors)} lỗi"
        self.finished.emit(all_rows, summary)


class BatchOcrDialog(QDialog):
    def __init__(
        self,
        repository: InvoiceRepository,
        product_repository: ProductRepository,
        business_engine: InvoiceBusinessEngine,
        product_matcher: ProductMatcher,
        excel_service: InvoiceExcelExportService,
        image_service: ImageService,
        template_path: Path | None,
        ocr_api_client: OcrApiClient,
        ocr_config: OcrRunConfig | None,
        parent=None,
    ):
        super().__init__(parent)
        self._repository = repository
        self._product_matcher = product_matcher
        self._business_engine = business_engine
        self._excel_service = excel_service
        self._image_service = image_service
        self._template_path = template_path
        self._ocr_client = ocr_api_client
        self._ocr_config = ocr_config

        self._all_rows: list[InvoiceExportRow] = []
        self._invoice_groups: dict[str, list[InvoiceExportRow]] = {}
        self._worker: _BatchWorker | None = None
        self._thread: QThread | None = None

        self._build_ui()
        self._populate()
        self.setWindowTitle("OCR & Xuất hàng loạt")
        self.resize(700, 450)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        instr = QLabel("Chọn hóa đơn cần nhận dạng OCR và xuất Excel:")
        layout.addWidget(instr)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            ["Chọn", "Số hóa đơn", "Công ty", "Số ảnh"]
        )
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        self.status_label = QLabel("")
        layout.addWidget(self.status_label)

        btn_layout = QHBoxLayout()
        self.start_btn = QPushButton(
            self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay),
            "Bắt đầu",
        )
        self.start_btn.clicked.connect(self._start_batch)
        self.export_btn = QPushButton(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton),
            "Xuất Excel…",
        )
        self.export_btn.clicked.connect(self._export)
        self.export_btn.setEnabled(False)
        self.cancel_btn = QPushButton("Đóng")
        self.cancel_btn.clicked.connect(self.reject)

        btn_layout.addWidget(self.start_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(self.export_btn)
        btn_layout.addWidget(self.cancel_btn)
        layout.addLayout(btn_layout)

    def _populate(self) -> None:
        invoices = self._repository.list_all()
        if not invoices:
            self.table.insertRow(0)
            no_data = QTableWidgetItem("Chưa có hồ sơ nào")
            no_data.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(0, 0, no_data)
            self.table.setSpan(0, 0, 1, self.table.columnCount())
            return
        for invoice in invoices:
            row = self.table.rowCount()
            self.table.insertRow(row)
            cb = QCheckBox()
            cb.setChecked(True)
            self.table.setCellWidget(row, 0, cb)
            doc_num = invoice.document_number or ""
            company = invoice.seller or ""
            image_count = len(self._repository.list_images(invoice.id))
            self.table.setItem(row, 1, QTableWidgetItem(doc_num))
            self.table.setItem(row, 2, QTableWidgetItem(company))
            self.table.setItem(row, 3, QTableWidgetItem(str(image_count)))
            self.table.item(row, 1).setData(Qt.ItemDataRole.UserRole, invoice.id)

    def _selected_invoices(self) -> list[Invoice]:
        selected: list[Invoice] = []
        for row in range(self.table.rowCount()):
            cb = self.table.cellWidget(row, 0)
            if isinstance(cb, QCheckBox) and cb.isChecked():
                invoice_id = self.table.item(row, 1).data(Qt.ItemDataRole.UserRole)
                invoice = self._repository.get(invoice_id)
                if invoice is not None:
                    selected.append(invoice)
        return selected

    def _start_batch(self) -> None:
        if self._ocr_config is None or not self._ocr_config.api_key.strip():
            QMessageBox.warning(
                self,
                "Chưa cấu hình OCR",
                "Vui lòng cấu hình OCR trước (Cài đặt → Cấu hình OCR).",
            )
            return
        if self._template_path is None or not self._template_path.is_file():
            QMessageBox.warning(
                self,
                "Thiếu template Excel",
                "Không tìm thấy file template xuất kho.xls trong thư mục data/.",
            )
            return

        invoices = self._selected_invoices()
        if not invoices:
            QMessageBox.information(self, "Chưa chọn", "Chọn ít nhất một hóa đơn.")
            return

        total_images = sum(
            len(self._repository.list_images(inv.id)) for inv in invoices
        )
        if total_images == 0:
            QMessageBox.information(
                self, "Không có ảnh", "Các hóa đơn được chọn chưa có ảnh."
            )
            return

        self._all_rows = []
        self._invoice_groups = {}
        self._set_ui_busy(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setMaximum(total_images)
        self.progress_bar.setValue(0)
        self.status_label.setText("Đang khởi tạo…")

        self._thread = QThread(self)
        self._worker = _BatchWorker(
            invoices,
            self._ocr_client,
            self._ocr_config,
            self._product_matcher,
            self._business_engine,
            self._repository,
            self._image_service,
        )
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(self._on_batch_finished)
        self._worker.error.connect(self._on_worker_error)
        self._worker.finished.connect(self._thread.quit)
        self._worker.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._thread.deleteLater)
        self._thread.start()

    def _on_progress(self, done: int, total: int, image_name: str) -> None:
        self.progress_bar.setValue(done)
        self.status_label.setText(f"({done}/{total}) {image_name}")

    def _on_batch_finished(self, rows: list, summary: str) -> None:
        self._all_rows = rows
        self._invoice_groups = getattr(self._worker, "_invoice_groups", {})
        self._set_ui_busy(False)
        self.status_label.setText(summary)
        worker_errors = getattr(self._worker, "_errors", [])
        if rows:
            self.export_btn.setEnabled(True)
        if worker_errors and not rows:
            detail = "\n".join(worker_errors[:10])
            if len(worker_errors) > 10:
                detail += f"\n…và {len(worker_errors) - 10} lỗi khác"
            QMessageBox.warning(self, "Kết quả xử lý", detail)

    def _on_worker_error(self, message: str) -> None:
        self._set_ui_busy(False)
        QMessageBox.critical(self, "Lỗi xử lý", message)

    def _set_ui_busy(self, busy: bool) -> None:
        self.start_btn.setEnabled(not busy)
        self.table.setEnabled(not busy)

    def _export(self) -> None:
        if not self._all_rows:
            QMessageBox.information(self, "Không có dữ liệu", "Chưa có dòng dữ liệu nào để xuất.")
            return
        self.status_label.setText("Đang mở hộp thoại chọn thư mục…")
        invoices = self._selected_invoices()
        output_dir = QFileDialog.getExistingDirectory(
            self,
            "Chọn thư mục xuất Excel",
            str(self._template_path.parent),
        )
        if not output_dir:
            self.status_label.setText("Đã hủy xuất Excel")
            return
        output_dir = Path(output_dir)
        exported = 0
        errors: list[str] = []
        for inv in invoices:
            rows = self._invoice_groups.get(inv.id, [])
            if not rows:
                continue
            meta = InvoiceExportMetadata(
                company_name=inv.seller or "",
                company_address=inv.address or "",
                tax_id=inv.tax_code or "",
                created_date=inv.document_date or "",
            )
            filename = f"{inv.document_number or inv.id}.xlsx"
            try:
                output_path = next_available_export_path(output_dir / filename)
                self._excel_service.export(
                    self._template_path, output_path, rows, meta
                )
                exported += len(rows)
            except Exception as exc:
                errors.append(f"{filename}: {exc}")
        if errors:
            detail = "\n".join(errors[:5])
            if len(errors) > 5:
                detail += f"\n…và {len(errors) - 5} lỗi khác"
            QMessageBox.warning(self, "Kết quả xuất", detail)
        if exported:
            self.status_label.setText(f"Đã xuất {exported} dòng vào {output_dir}")
            QMessageBox.information(
                self,
                "Xuất thành công",
                f"Đã xuất {exported} dòng vào thư mục:\n{output_dir}",
            )
