from __future__ import annotations

from app.database.connection import Database


MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE invoices (
        id TEXT PRIMARY KEY,
        document_type TEXT NOT NULL DEFAULT 'Hóa đơn',
        document_number TEXT NOT NULL DEFAULT '',
        document_date TEXT NOT NULL DEFAULT '',
        seller TEXT NOT NULL DEFAULT '',
        receiver TEXT NOT NULL DEFAULT '',
        address TEXT NOT NULL DEFAULT '',
        tax_code TEXT NOT NULL DEFAULT '',
        creator TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'draft',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE INDEX idx_invoices_updated_at ON invoices(updated_at DESC);
    CREATE INDEX idx_invoices_document_number ON invoices(document_number);

    CREATE TABLE invoice_images (
        id TEXT PRIMARY KEY,
        invoice_id TEXT NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
        original_name TEXT NOT NULL,
        relative_path TEXT NOT NULL UNIQUE,
        display_order INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );

    CREATE INDEX idx_invoice_images_invoice ON invoice_images(invoice_id, display_order);

    CREATE TABLE edit_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_id TEXT NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
        action TEXT NOT NULL,
        details TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );

    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE invoice_items (
        id TEXT PRIMARY KEY,
        invoice_id TEXT NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
        line_number INTEGER NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        product_code TEXT NOT NULL DEFAULT '',
        unit TEXT NOT NULL DEFAULT '',
        requested_quantity TEXT NOT NULL DEFAULT '',
        actual_quantity TEXT NOT NULL DEFAULT '',
        unit_price TEXT NOT NULL DEFAULT '',
        amount TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        UNIQUE(invoice_id, line_number)
    );

    CREATE INDEX idx_invoice_items_invoice
        ON invoice_items(invoice_id, line_number);
    """,
    """
    ALTER TABLE invoice_images
        ADD COLUMN ocr_status TEXT NOT NULL DEFAULT 'pending';
    ALTER TABLE invoice_images
        ADD COLUMN ocr_confidence REAL;
    ALTER TABLE invoice_images
        ADD COLUMN ocr_message TEXT NOT NULL DEFAULT '';

    CREATE INDEX idx_invoice_images_ocr_status
        ON invoice_images(ocr_status, display_order);
    """,
)


def run_migrations(database: Database) -> None:
    with database.connect() as connection:
        current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        for version, script in enumerate(MIGRATIONS, start=1):
            if version <= current_version:
                continue
            connection.executescript(script)
            connection.execute(f"PRAGMA user_version = {version}")
