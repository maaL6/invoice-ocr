from __future__ import annotations

import sqlite3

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
    """
    CREATE TABLE product_imports (
        id TEXT PRIMARY KEY,
        source_path TEXT NOT NULL,
        source_name TEXT NOT NULL,
        sheet_name TEXT NOT NULL,
        imported_at TEXT NOT NULL,
        row_count INTEGER NOT NULL DEFAULT 0,
        created_count INTEGER NOT NULL DEFAULT 0,
        updated_count INTEGER NOT NULL DEFAULT 0,
        unchanged_count INTEGER NOT NULL DEFAULT 0,
        price_change_count INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE products (
        id TEXT PRIMARY KEY,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        normalized_name TEXT NOT NULL,
        product_key TEXT NOT NULL UNIQUE,
        category TEXT NOT NULL DEFAULT '',
        unit TEXT NOT NULL DEFAULT '',
        origin TEXT NOT NULL DEFAULT '',
        specification TEXT NOT NULL DEFAULT '',
        print_yield TEXT NOT NULL DEFAULT '',
        unit_price TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        effective_date TEXT NOT NULL DEFAULT '',
        source_import_id TEXT REFERENCES product_imports(id) ON DELETE SET NULL,
        source_row INTEGER,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE INDEX idx_products_normalized_name ON products(normalized_name);
    CREATE INDEX idx_products_category ON products(category, normalized_name);

    CREATE TABLE product_aliases (
        id TEXT PRIMARY KEY,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        alias_text TEXT NOT NULL,
        normalized_alias TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'manual',
        confidence REAL NOT NULL DEFAULT 1.0,
        created_at TEXT NOT NULL,
        UNIQUE(product_id, normalized_alias)
    );

    CREATE INDEX idx_product_aliases_normalized ON product_aliases(normalized_alias);

    CREATE TABLE product_price_history (
        id TEXT PRIMARY KEY,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        unit_price TEXT NOT NULL,
        effective_date TEXT NOT NULL DEFAULT '',
        source_import_id TEXT REFERENCES product_imports(id) ON DELETE SET NULL,
        source_row INTEGER,
        created_at TEXT NOT NULL
    );

    CREATE INDEX idx_product_price_history_product
        ON product_price_history(product_id, created_at DESC);

    CREATE TABLE product_import_rows (
        id TEXT PRIMARY KEY,
        import_id TEXT NOT NULL REFERENCES product_imports(id) ON DELETE CASCADE,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        source_row INTEGER NOT NULL,
        source_name TEXT NOT NULL,
        product_key TEXT NOT NULL,
        outcome TEXT NOT NULL
    );

    CREATE INDEX idx_product_import_rows_import
        ON product_import_rows(import_id, source_row);
    CREATE INDEX idx_product_import_rows_product
        ON product_import_rows(product_id, import_id);

    ALTER TABLE invoice_items ADD COLUMN product_id TEXT REFERENCES products(id);
    CREATE INDEX idx_invoice_items_product ON invoice_items(product_id);
    """,
    """
    ALTER TABLE invoice_images ADD COLUMN thumbnail_relative_path TEXT NOT NULL DEFAULT '';
    ALTER TABLE invoice_images ADD COLUMN processed_relative_path TEXT NOT NULL DEFAULT '';
    ALTER TABLE invoice_images ADD COLUMN mime_type TEXT NOT NULL DEFAULT '';
    ALTER TABLE invoice_images ADD COLUMN width INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE invoice_images ADD COLUMN height INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE invoice_images ADD COLUMN file_size INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE invoice_images ADD COLUMN exif_orientation INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE invoice_images ADD COLUMN rotation INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE invoice_images ADD COLUMN crop_points TEXT NOT NULL DEFAULT '';
    ALTER TABLE invoice_images ADD COLUMN preset TEXT NOT NULL DEFAULT 'original';
    ALTER TABLE invoice_images ADD COLUMN processing_status TEXT NOT NULL DEFAULT 'ready';
    ALTER TABLE invoice_images ADD COLUMN processing_message TEXT NOT NULL DEFAULT '';
    ALTER TABLE invoice_images ADD COLUMN original_checksum TEXT NOT NULL DEFAULT '';
    ALTER TABLE invoice_images ADD COLUMN edit_version INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE invoice_images ADD COLUMN updated_at TEXT NOT NULL DEFAULT '';

    CREATE INDEX idx_invoice_images_processing_status
        ON invoice_images(processing_status, display_order);
    """,
    """
    CREATE TABLE IF NOT EXISTS ocr_lab_documents (
        id TEXT PRIMARY KEY,
        image_path TEXT NOT NULL UNIQUE,
        image_name TEXT NOT NULL,
        document_date TEXT NOT NULL DEFAULT '',
        note_text TEXT NOT NULL DEFAULT '',
        original_ocr_json TEXT NOT NULL DEFAULT '',
        corrected_ocr_json TEXT NOT NULL DEFAULT '',
        raw_response TEXT NOT NULL DEFAULT '',
        added_to_batch INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL,
        sort_index INTEGER NOT NULL DEFAULT 0
    );

    CREATE INDEX IF NOT EXISTS idx_ocr_lab_documents_batch
        ON ocr_lab_documents(added_to_batch, updated_at);

    CREATE TABLE IF NOT EXISTS ocr_lab_settings (
        setting_key TEXT PRIMARY KEY,
        setting_value TEXT NOT NULL DEFAULT ''
    );
    """,
    """
    CREATE TABLE invoice_image_ocr (
        image_id TEXT PRIMARY KEY REFERENCES invoice_images(id) ON DELETE CASCADE,
        original_ocr_json TEXT NOT NULL DEFAULT '',
        raw_response TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL
    );
    """,
    """
    ALTER TABLE invoice_image_ocr ADD COLUMN source_edit_version INTEGER;

    UPDATE invoice_image_ocr
    SET source_edit_version = (
        SELECT CASE
            WHEN invoice_image_ocr.updated_at >= invoice_images.updated_at
                THEN invoice_images.edit_version
            ELSE NULL
        END
        FROM invoice_images
        WHERE invoice_images.id = invoice_image_ocr.image_id
    );
    """,
    """
    ALTER TABLE invoice_items
        ADD COLUMN ocr_source_text TEXT NOT NULL DEFAULT '';
    """,
    """
    ALTER TABLE invoice_items ADD COLUMN image_id TEXT NOT NULL DEFAULT '';
    CREATE INDEX idx_invoice_items_image ON invoice_items(image_id);
    """,
    """
    CREATE TABLE invoice_items_new (
        id TEXT PRIMARY KEY,
        invoice_id TEXT NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
        image_id TEXT NOT NULL DEFAULT '',
        line_number INTEGER NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        product_code TEXT NOT NULL DEFAULT '',
        unit TEXT NOT NULL DEFAULT '',
        requested_quantity TEXT NOT NULL DEFAULT '',
        actual_quantity TEXT NOT NULL DEFAULT '',
        unit_price TEXT NOT NULL DEFAULT '',
        amount TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        product_id TEXT REFERENCES products(id),
        ocr_source_text TEXT NOT NULL DEFAULT '',
        UNIQUE(invoice_id, image_id, line_number)
    );

    INSERT INTO invoice_items_new (
        id, invoice_id, image_id, line_number,
        description, product_code, unit,
        requested_quantity, actual_quantity, unit_price, amount, notes,
        product_id, ocr_source_text
    )
    SELECT
        id, invoice_id, image_id, line_number,
        description, product_code, unit,
        requested_quantity, actual_quantity, unit_price, amount, notes,
        product_id, ocr_source_text
    FROM invoice_items;

    DROP TABLE invoice_items;
    ALTER TABLE invoice_items_new RENAME TO invoice_items;

    CREATE INDEX idx_invoice_items_invoice ON invoice_items(invoice_id, line_number);
    CREATE INDEX idx_invoice_items_product ON invoice_items(product_id);
    CREATE INDEX idx_invoice_items_image ON invoice_items(image_id);
    """,
    """
    ALTER TABLE invoice_images
        ADD COLUMN ocr_input_relative_path TEXT NOT NULL DEFAULT '';
    ALTER TABLE invoice_images
        ADD COLUMN ocr_input_fingerprint TEXT NOT NULL DEFAULT '';
    ALTER TABLE invoice_images
        ADD COLUMN auto_crop_points TEXT NOT NULL DEFAULT '';
    ALTER TABLE invoice_images
        ADD COLUMN auto_crop_detected INTEGER NOT NULL DEFAULT 0;

    ALTER TABLE invoice_image_ocr
        ADD COLUMN source_ocr_input_fingerprint TEXT NOT NULL DEFAULT '';
    """,
    """
    ALTER TABLE invoice_images ADD COLUMN document_date TEXT NOT NULL DEFAULT '';
    ALTER TABLE invoice_images ADD COLUMN note_text TEXT NOT NULL DEFAULT '';
    """,
    """
    ALTER TABLE invoice_items ADD COLUMN price_overridden INTEGER NOT NULL DEFAULT 0;
    """,
    """
    -- Product catalog data is owned by one invoice.  OCR aliases are deliberately
    -- global and point at a stable product_key, never at an invoice-local product id.
    -- This development migration discards the former shared catalog; invoice rows
    -- keep their captured text/prices but are unlinked from the removed products.
    PRAGMA foreign_keys = OFF;

    UPDATE invoice_items SET product_id = NULL;
    DROP TABLE product_import_rows;
    DROP TABLE product_price_history;
    DROP TABLE product_aliases;
    DROP TABLE products;
    DROP TABLE product_imports;

    CREATE TABLE product_concepts (
        product_key TEXT PRIMARY KEY,
        canonical_name TEXT NOT NULL,
        normalized_name TEXT NOT NULL,
        unit TEXT NOT NULL DEFAULT '',
        specification TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE global_product_aliases (
        id TEXT PRIMARY KEY,
        product_key TEXT NOT NULL REFERENCES product_concepts(product_key),
        alias_text TEXT NOT NULL,
        normalized_alias TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'manual',
        confidence REAL NOT NULL DEFAULT 1.0,
        usage_count INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(product_key, normalized_alias)
    );

    CREATE INDEX idx_global_product_aliases_normalized
        ON global_product_aliases(normalized_alias);

    CREATE TABLE product_imports (
        id TEXT PRIMARY KEY,
        invoice_id TEXT REFERENCES invoices(id) ON DELETE CASCADE,
        source_path TEXT NOT NULL,
        source_name TEXT NOT NULL,
        sheet_name TEXT NOT NULL,
        imported_at TEXT NOT NULL,
        row_count INTEGER NOT NULL DEFAULT 0,
        created_count INTEGER NOT NULL DEFAULT 0,
        updated_count INTEGER NOT NULL DEFAULT 0,
        unchanged_count INTEGER NOT NULL DEFAULT 0,
        price_change_count INTEGER NOT NULL DEFAULT 0,
        removed_count INTEGER NOT NULL DEFAULT 0,
        import_mode TEXT NOT NULL DEFAULT 'merge'
    );

    CREATE INDEX idx_product_imports_invoice
        ON product_imports(invoice_id, imported_at DESC);

    CREATE TABLE products (
        id TEXT PRIMARY KEY,
        invoice_id TEXT REFERENCES invoices(id) ON DELETE CASCADE,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        normalized_name TEXT NOT NULL,
        product_key TEXT NOT NULL REFERENCES product_concepts(product_key),
        category TEXT NOT NULL DEFAULT '',
        unit TEXT NOT NULL DEFAULT '',
        origin TEXT NOT NULL DEFAULT '',
        specification TEXT NOT NULL DEFAULT '',
        print_yield TEXT NOT NULL DEFAULT '',
        unit_price TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        effective_date TEXT NOT NULL DEFAULT '',
        source_import_id TEXT REFERENCES product_imports(id) ON DELETE SET NULL,
        source_row INTEGER,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE UNIQUE INDEX idx_products_invoice_key
        ON products(invoice_id, product_key) WHERE invoice_id IS NOT NULL;
    CREATE UNIQUE INDEX idx_products_unscoped_key
        ON products(product_key) WHERE invoice_id IS NULL;
    CREATE INDEX idx_products_invoice_name
        ON products(invoice_id, normalized_name);
    CREATE INDEX idx_products_invoice_category
        ON products(invoice_id, category, normalized_name);

    CREATE TABLE product_price_history (
        id TEXT PRIMARY KEY,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        unit_price TEXT NOT NULL,
        effective_date TEXT NOT NULL DEFAULT '',
        source_import_id TEXT REFERENCES product_imports(id) ON DELETE SET NULL,
        source_row INTEGER,
        created_at TEXT NOT NULL
    );

    CREATE INDEX idx_product_price_history_product
        ON product_price_history(product_id, created_at DESC);

    CREATE TABLE product_import_rows (
        id TEXT PRIMARY KEY,
        import_id TEXT NOT NULL REFERENCES product_imports(id) ON DELETE CASCADE,
        product_id TEXT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        source_row INTEGER NOT NULL,
        source_name TEXT NOT NULL,
        product_key TEXT NOT NULL,
        outcome TEXT NOT NULL
    );

    CREATE INDEX idx_product_import_rows_import
        ON product_import_rows(import_id, source_row);
    CREATE INDEX idx_product_import_rows_product
        ON product_import_rows(product_id, import_id);

    CREATE TABLE invoice_items_scoped_catalog (
        id TEXT PRIMARY KEY,
        invoice_id TEXT NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
        image_id TEXT NOT NULL DEFAULT '',
        line_number INTEGER NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        product_code TEXT NOT NULL DEFAULT '',
        unit TEXT NOT NULL DEFAULT '',
        requested_quantity TEXT NOT NULL DEFAULT '',
        actual_quantity TEXT NOT NULL DEFAULT '',
        unit_price TEXT NOT NULL DEFAULT '',
        amount TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        product_id TEXT REFERENCES products(id) ON DELETE SET NULL,
        ocr_source_text TEXT NOT NULL DEFAULT '',
        price_overridden INTEGER NOT NULL DEFAULT 0,
        UNIQUE(invoice_id, image_id, line_number)
    );

    INSERT INTO invoice_items_scoped_catalog (
        id, invoice_id, image_id, line_number, description, product_code, unit,
        requested_quantity, actual_quantity, unit_price, amount, notes,
        product_id, ocr_source_text, price_overridden
    )
    SELECT
        id, invoice_id, image_id, line_number, description, product_code, unit,
        requested_quantity, actual_quantity, unit_price, amount, notes,
        NULL, ocr_source_text, price_overridden
    FROM invoice_items;

    DROP TABLE invoice_items;
    ALTER TABLE invoice_items_scoped_catalog RENAME TO invoice_items;
    CREATE INDEX idx_invoice_items_invoice ON invoice_items(invoice_id, line_number);
    CREATE INDEX idx_invoice_items_product ON invoice_items(product_id);
    CREATE INDEX idx_invoice_items_image ON invoice_items(image_id);

    CREATE TRIGGER trg_invoice_items_product_scope_insert
    BEFORE INSERT ON invoice_items
    WHEN NEW.product_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM products p
        WHERE p.id = NEW.product_id AND p.invoice_id = NEW.invoice_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'product does not belong to invoice catalog');
    END;

    CREATE TRIGGER trg_invoice_items_product_scope_update
    BEFORE UPDATE OF product_id, invoice_id ON invoice_items
    WHEN NEW.product_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM products p
        WHERE p.id = NEW.product_id AND p.invoice_id = NEW.invoice_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'product does not belong to invoice catalog');
    END;

    PRAGMA foreign_keys = ON;
    """,
    """
    ALTER TABLE invoices
        ADD COLUMN use_image_dates INTEGER NOT NULL DEFAULT 0;
    """,
    """
    ALTER TABLE invoices
        ADD COLUMN use_image_notes INTEGER NOT NULL DEFAULT 0;
    """,
)


_COMPATIBLE_COLUMN_MIGRATIONS: dict[int, tuple[tuple[str, str, str], ...]] = {
    # Hai nhánh từng phát hành migration 12/13 với nội dung khác nhau. Áp từng
    # cột giúp database đã chạy một trong hai lịch sử vẫn nâng cấp an toàn.
    12: (
        ("invoice_images", "ocr_input_relative_path", "TEXT NOT NULL DEFAULT ''"),
        ("invoice_images", "ocr_input_fingerprint", "TEXT NOT NULL DEFAULT ''"),
        ("invoice_images", "auto_crop_points", "TEXT NOT NULL DEFAULT ''"),
        ("invoice_images", "auto_crop_detected", "INTEGER NOT NULL DEFAULT 0"),
        (
            "invoice_image_ocr",
            "source_ocr_input_fingerprint",
            "TEXT NOT NULL DEFAULT ''",
        ),
    ),
    13: (
        ("invoice_images", "document_date", "TEXT NOT NULL DEFAULT ''"),
        ("invoice_images", "note_text", "TEXT NOT NULL DEFAULT ''"),
    ),
    14: (
        ("invoice_items", "price_overridden", "INTEGER NOT NULL DEFAULT 0"),
    ),
    16: (
        ("invoices", "use_image_dates", "INTEGER NOT NULL DEFAULT 0"),
    ),
    17: (
        ("invoices", "use_image_notes", "INTEGER NOT NULL DEFAULT 0"),
    ),
}


def _ensure_columns(
    connection: sqlite3.Connection,
    columns: tuple[tuple[str, str, str], ...],
) -> None:
    known_by_table: dict[str, set[str]] = {}
    for table, column, definition in columns:
        known = known_by_table.setdefault(
            table,
            {
                str(row[1])
                for row in connection.execute(f"PRAGMA table_info({table})")
            },
        )
        if column in known:
            continue
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        known.add(column)


def run_migrations(database: Database) -> None:
    with database.connect() as connection:
        current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        for version, script in enumerate(MIGRATIONS, start=1):
            if version <= current_version:
                continue
            compatible_columns = _COMPATIBLE_COLUMN_MIGRATIONS.get(version)
            if compatible_columns is None:
                connection.executescript(script)
            else:
                _ensure_columns(connection, compatible_columns)
            connection.execute(f"PRAGMA user_version = {version}")

        # Reconcile databases whose user_version already came from either
        # divergent branch, so skipped version numbers cannot hide missing columns.
        for columns in _COMPATIBLE_COLUMN_MIGRATIONS.values():
            _ensure_columns(connection, columns)
