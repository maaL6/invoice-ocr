from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from app.database.connection import Database
from app.domain.invoice import utc_now
from app.ocr_lab.models import OcrTableResult, normalize_ocr_payload


@dataclass(frozen=True, slots=True)
class SavedOcrDocument:
    id: str
    image_path: str
    image_name: str
    document_date: str = ""
    note_text: str = ""
    original_ocr_json: str = ""
    corrected_ocr_json: str = ""
    raw_response: str = ""
    added_to_batch: bool = False
    sort_index: int = 0
    updated_at: str = ""

    def original_result(self) -> OcrTableResult | None:
        return _result_from_json(self.original_ocr_json)

    def corrected_result(self) -> OcrTableResult | None:
        return _result_from_json(self.corrected_ocr_json)


@dataclass(frozen=True, slots=True)
class OcrSessionStateUpdate:
    image_path: Path
    document_date: str
    note_text: str
    original_result: OcrTableResult | None
    corrected_result: OcrTableResult | None
    raw_response: str
    added_to_batch: bool


class OcrSessionStore:
    """Lưu kết quả từng ảnh để đổi ảnh hoặc mở lại ứng dụng không bị mất dữ liệu."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self._initialize()

    def _initialize(self) -> None:
        with self.database.connect() as connection:
            connection.execute(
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
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_ocr_lab_documents_batch "
                "ON ocr_lab_documents(added_to_batch, updated_at)"
            )
            columns = {
                str(row[1])
                for row in connection.execute(
                    "PRAGMA table_info(ocr_lab_documents)"
                ).fetchall()
            }
            if "sort_index" not in columns:
                connection.execute(
                    "ALTER TABLE ocr_lab_documents "
                    "ADD COLUMN sort_index INTEGER NOT NULL DEFAULT 0"
                )
                existing = connection.execute(
                    "SELECT id FROM ocr_lab_documents ORDER BY updated_at, image_name"
                ).fetchall()
                for index, row in enumerate(existing):
                    connection.execute(
                        "UPDATE ocr_lab_documents SET sort_index=? WHERE id=?",
                        (index, str(row[0])),
                    )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS ocr_lab_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL DEFAULT ''
                )
                """
            )

    def ensure_image(self, image_path: Path | str, image_id: str = "") -> SavedOcrDocument:
        path = str(Path(image_path).expanduser().resolve())
        existing = self.get(path)
        if existing is not None:
            return existing
        now = utc_now()
        record_id = image_id or str(uuid4())
        with self.database.connect() as connection:
            next_sort_index = int(
                connection.execute(
                    "SELECT COALESCE(MAX(sort_index), -1) + 1 FROM ocr_lab_documents"
                ).fetchone()[0]
            )
            connection.execute(
                """
                INSERT INTO ocr_lab_documents(
                    id, image_path, image_name, sort_index, updated_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (record_id, path, Path(path).name, next_sort_index, now),
            )
        return self.get(path) or SavedOcrDocument(record_id, path, Path(path).name)

    def get(self, image_path: Path | str) -> SavedOcrDocument | None:
        path = str(Path(image_path).expanduser().resolve())
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM ocr_lab_documents WHERE image_path = ?", (path,)
            ).fetchone()
        return self._from_row(row) if row is not None else None

    def list_all(self) -> list[SavedOcrDocument]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM ocr_lab_documents ORDER BY sort_index, image_name"
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def save_order(self, image_paths: list[Path | str]) -> None:
        with self.database.connect() as connection:
            for index, image_path in enumerate(image_paths):
                path = str(Path(image_path).expanduser().resolve())
                connection.execute(
                    "UPDATE ocr_lab_documents SET sort_index=? WHERE image_path=?",
                    (index, path),
                )

    def get_setting(self, key: str, default: str = "") -> str:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT setting_value FROM ocr_lab_settings WHERE setting_key=?",
                (key,),
            ).fetchone()
        return str(row[0]) if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        self.set_settings({key: value})

    def set_settings(self, settings: Mapping[str, str]) -> None:
        if not settings:
            return
        with self.database.connect() as connection:
            connection.executemany(
                """
                INSERT INTO ocr_lab_settings(setting_key, setting_value)
                VALUES (?, ?)
                ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value
                """,
                [(key, value) for key, value in settings.items()],
            )

    def save_state(
        self,
        image_path: Path | str,
        *,
        document_date: str,
        note_text: str,
        original_result: OcrTableResult | None,
        corrected_result: OcrTableResult | None,
        raw_response: str,
        added_to_batch: bool,
    ) -> SavedOcrDocument:
        path = Path(image_path).expanduser().resolve()
        self.save_states(
            (
                OcrSessionStateUpdate(
                    image_path=path,
                    document_date=document_date,
                    note_text=note_text,
                    original_result=original_result,
                    corrected_result=corrected_result,
                    raw_response=raw_response,
                    added_to_batch=added_to_batch,
                ),
            )
        )
        return self.get(path) or SavedOcrDocument(
            str(uuid4()), str(path), path.name
        )

    def save_states(self, states: Iterable[OcrSessionStateUpdate]) -> None:
        """Lưu nhiều ảnh trong một transaction để tránh mở SQLite lặp lại."""

        updates = list(states)
        if not updates:
            return
        now = utc_now()
        with self.database.connect() as connection:
            next_sort_index = int(
                connection.execute(
                    "SELECT COALESCE(MAX(sort_index), -1) + 1 FROM ocr_lab_documents"
                ).fetchone()[0]
            )
            for state in updates:
                path = str(state.image_path.expanduser().resolve())
                values = (
                    state.document_date.strip(),
                    state.note_text.strip(),
                    state.original_result.to_json()
                    if state.original_result is not None
                    else "",
                    state.corrected_result.to_json()
                    if state.corrected_result is not None
                    else "",
                    state.raw_response,
                    int(state.added_to_batch),
                    now,
                    path,
                )
                cursor = connection.execute(
                    """
                    UPDATE ocr_lab_documents SET
                        document_date=?, note_text=?, original_ocr_json=?,
                        corrected_ocr_json=?, raw_response=?, added_to_batch=?, updated_at=?
                    WHERE image_path=?
                    """,
                    values,
                )
                if cursor.rowcount:
                    continue
                connection.execute(
                    """
                    INSERT INTO ocr_lab_documents(
                        id, image_path, image_name, document_date, note_text,
                        original_ocr_json, corrected_ocr_json, raw_response,
                        added_to_batch, sort_index, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid4()),
                        path,
                        Path(path).name,
                        *values[:6],
                        next_sort_index,
                        now,
                    ),
                )
                next_sort_index += 1

    def remove(self, image_path: Path | str) -> None:
        path = str(Path(image_path).expanduser().resolve())
        with self.database.connect() as connection:
            connection.execute("DELETE FROM ocr_lab_documents WHERE image_path = ?", (path,))

    def batch_count(self) -> int:
        with self.database.connect() as connection:
            return int(
                connection.execute(
                    "SELECT COUNT(*) FROM ocr_lab_documents WHERE added_to_batch = 1"
                ).fetchone()[0]
            )

    @staticmethod
    def _from_row(row: object) -> SavedOcrDocument:
        values = dict(row)  # type: ignore[arg-type]
        return SavedOcrDocument(
            id=str(values["id"]),
            image_path=str(values["image_path"]),
            image_name=str(values["image_name"]),
            document_date=str(values["document_date"]),
            note_text=str(values["note_text"]),
            original_ocr_json=str(values["original_ocr_json"]),
            corrected_ocr_json=str(values["corrected_ocr_json"]),
            raw_response=str(values["raw_response"]),
            added_to_batch=bool(values["added_to_batch"]),
            sort_index=int(values.get("sort_index") or 0),
            updated_at=str(values["updated_at"]),
        )


def _result_from_json(value: str) -> OcrTableResult | None:
    if not value.strip():
        return None
    try:
        return normalize_ocr_payload(json.loads(value))
    except (ValueError, json.JSONDecodeError, TypeError):
        return None
