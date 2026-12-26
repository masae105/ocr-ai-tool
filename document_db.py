import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from db_backend import (
    Connection,
    PostgresConnection,
    add_missing_columns,
    begin_document_write,
    connect,
    id_column,
)


PROJECT_ROOT = Path(__file__).resolve().parent
DATA_DIR = PROJECT_ROOT / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
DATABASE_PATH = DATA_DIR / "invoices.db"


@contextmanager
def _connection() -> Iterator[Connection]:
    connection = connect(DATABASE_PATH, timeout=10)
    try:
        yield connection
    finally:
        connection.close()


def init_document_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

    with _connection() as connection:
        integer_type = "BIGINT" if isinstance(connection, PostgresConnection) else "INTEGER"
        timestamp_default = (
            "(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')"
            if isinstance(connection, PostgresConnection)
            else "CURRENT_TIMESTAMP"
        )
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS documents (
                id {id_column(connection)},
                filename TEXT NOT NULL,
                document_type TEXT NOT NULL,
                transaction_date TEXT NOT NULL DEFAULT '',
                vendor_name TEXT NOT NULL DEFAULT '',
                account_title TEXT NOT NULL DEFAULT '',
                invoice_number TEXT,
                tax_breakdown TEXT NOT NULL DEFAULT '',
                total_amount {integer_type} NOT NULL DEFAULT 0,
                items_json TEXT NOT NULL DEFAULT '[]',
                file_path TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT {timestamp_default},
                amount_check TEXT NOT NULL DEFAULT '',
                ai_result_json TEXT NOT NULL DEFAULT '{{}}',
                extraction_method TEXT NOT NULL DEFAULT 'rule',
                account_reason TEXT NOT NULL DEFAULT '',
                possible_duplicate INTEGER NOT NULL DEFAULT 0,
                duplicate_ids_json TEXT NOT NULL DEFAULT '[]',
                needs_review INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        migrations = {
            "possible_duplicate": (
                "INTEGER NOT NULL DEFAULT 0"
            ),
            "duplicate_ids_json": (
                "TEXT NOT NULL DEFAULT '[]'"
            ),
            "needs_review": (
                "INTEGER NOT NULL DEFAULT 0"
            ),
        }
        add_missing_columns(connection, "documents", migrations)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_transaction_date "
            "ON documents(transaction_date)"
        )
        connection.commit()


def _serialize(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _normalize_vendor_name(value: str | None) -> str:
    return "".join((value or "").split()).casefold()


def _find_duplicate_ids(
    connection: Connection,
    transaction_date: str,
    vendor_name: str,
    total_amount: int,
    exclude_id: int | None = None,
) -> list[int]:
    normalized_vendor = _normalize_vendor_name(vendor_name)
    if not transaction_date or not normalized_vendor:
        return []

    query = (
        "SELECT id, vendor_name FROM documents "
        "WHERE transaction_date = ? AND total_amount = ?"
    )
    parameters: list[object] = [transaction_date, total_amount]
    if exclude_id is not None:
        query += " AND id != ?"
        parameters.append(exclude_id)

    return [
        int(row["id"])
        for row in connection.execute(query, parameters)
        if _normalize_vendor_name(row["vendor_name"]) == normalized_vendor
    ]


def _record_transaction_date(record: dict) -> str:
    return record.get("document_date") or record.get("invoice_date") or ""


def _record_vendor_name(record: dict) -> str:
    return record.get("issuer_name") or record.get("company_name") or ""


def create_document(record: dict, file_path: str) -> tuple[int, list[int]]:
    ai_result = record.get("ai_result") or {}
    with _connection() as connection:
        begin_document_write(connection)
        transaction_date = _record_transaction_date(record)
        vendor_name = _record_vendor_name(record)
        total_amount = record.get("total_amount") or 0
        duplicate_ids = _find_duplicate_ids(
            connection,
            transaction_date,
            vendor_name,
            total_amount,
        )
        query = """
            INSERT INTO documents (
                filename, document_type, transaction_date, vendor_name,
                account_title, invoice_number, tax_breakdown, total_amount,
                items_json, file_path, amount_check, ai_result_json,
                extraction_method, account_reason, possible_duplicate,
                duplicate_ids_json, needs_review
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
        if isinstance(connection, PostgresConnection):
            query += " RETURNING id"
        cursor = connection.execute(
            query,
            (
                record["filename"],
                record["document_type"],
                transaction_date,
                vendor_name,
                record.get("suggested_account_title") or "",
                record.get("invoice_number"),
                record.get("tax_rate_breakdown") or "",
                total_amount,
                _serialize(record.get("details") or []),
                file_path,
                record.get("amount_check") or "",
                _serialize(ai_result),
                record.get("extraction_method") or "rule",
                record.get("account_reason") or "",
                int(bool(duplicate_ids)),
                _serialize(duplicate_ids),
                int(bool(record.get("needs_review"))),
            ),
        )
        document_id = (
            cursor.fetchone()["id"]
            if isinstance(connection, PostgresConnection)
            else cursor.lastrowid
        )
        connection.commit()
        return int(document_id), duplicate_ids


def _row_to_record(row: sqlite3.Row | dict) -> dict:
    vendor_name = row["vendor_name"]
    return {
        "id": row["id"],
        "filename": row["filename"],
        "company_name": vendor_name,
        "issuer_name": vendor_name,
        "invoice_date": row["transaction_date"],
        "document_date": row["transaction_date"],
        "total_amount": row["total_amount"],
        "amount_check": row["amount_check"],
        "document_type": row["document_type"],
        "extraction_method": row["extraction_method"],
        "details": json.loads(row["items_json"]),
        "ai_result": json.loads(row["ai_result_json"]),
        "tax_rate_breakdown": row["tax_breakdown"],
        "invoice_number": row["invoice_number"],
        "suggested_account_title": row["account_title"],
        "account_reason": row["account_reason"],
        "possible_duplicate": bool(row["possible_duplicate"]),
        "duplicate_ids": json.loads(row["duplicate_ids_json"]),
        "needs_review": bool(row["needs_review"]),
    }


def list_documents(
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[list[dict], int]:
    conditions = []
    parameters: list[str] = []
    if start_date:
        conditions.append("transaction_date >= ?")
        parameters.append(start_date)
    if end_date:
        conditions.append("transaction_date <= ?")
        parameters.append(end_date)
    where_clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""

    with _connection() as connection:
        rows = connection.execute(
            "SELECT * FROM documents"
            + where_clause
            + " ORDER BY created_at DESC, id DESC",
            parameters,
        ).fetchall()
        total_amount = connection.execute(
            "SELECT COALESCE(SUM(total_amount), 0) AS total FROM documents" + where_clause,
            parameters,
        ).fetchone()["total"]
    records = [_row_to_record(row) for row in rows]
    duplicate_groups: dict[tuple[str, str, int], list[dict]] = {}
    for record in records:
        record["possible_duplicate"] = False
        record["duplicate_ids"] = []
        key = (
            record["document_date"] or "",
            _normalize_vendor_name(record["issuer_name"]),
            record["total_amount"],
        )
        if key[0] and key[1]:
            duplicate_groups.setdefault(key, []).append(record)

    for group in duplicate_groups.values():
        if len(group) < 2:
            continue
        for record in group:
            record["possible_duplicate"] = True
            record["duplicate_ids"] = sorted(
                other["id"] for other in group if other["id"] != record["id"]
            )
    return records, int(total_amount)


def update_document(
    document_id: int,
    record: dict,
    needs_review: bool = False,
) -> tuple[bool, list[int]]:
    with _connection() as connection:
        begin_document_write(connection)
        existing = connection.execute(
            "SELECT id FROM documents WHERE id = ?",
            (document_id,),
        ).fetchone()
        if existing is None:
            connection.rollback()
            return False, []

        transaction_date = _record_transaction_date(record)
        vendor_name = _record_vendor_name(record)
        total_amount = record.get("total_amount") or 0
        duplicate_ids = _find_duplicate_ids(
            connection,
            transaction_date,
            vendor_name,
            total_amount,
            exclude_id=document_id,
        )
        cursor = connection.execute(
            """
            UPDATE documents
            SET document_type = ?, transaction_date = ?, vendor_name = ?,
                account_title = ?, invoice_number = ?, tax_breakdown = ?,
                total_amount = ?, items_json = ?, amount_check = ?,
                ai_result_json = ?, extraction_method = ?, account_reason = ?,
                possible_duplicate = ?, duplicate_ids_json = ?, needs_review = ?
            WHERE id = ?
            """,
            (
                record["document_type"],
                transaction_date,
                vendor_name,
                record.get("suggested_account_title") or "",
                record.get("invoice_number"),
                record.get("tax_rate_breakdown") or "",
                total_amount,
                _serialize(record.get("details") or []),
                record.get("amount_check") or "",
                _serialize(record.get("ai_result") or {}),
                record.get("extraction_method") or "rule",
                record.get("account_reason") or "",
                int(bool(duplicate_ids)),
                _serialize(duplicate_ids),
                int(needs_review),
                document_id,
            ),
        )
        connection.commit()
        return cursor.rowcount > 0, duplicate_ids


def get_document_source(document_id: int) -> dict | None:
    with _connection() as connection:
        row = connection.execute(
            "SELECT filename, file_path FROM documents WHERE id = ?",
            (document_id,),
        ).fetchone()
    return dict(row) if row else None


def delete_document(document_id: int) -> tuple[bool, str | None]:
    with _connection() as connection:
        row = connection.execute(
            "SELECT file_path FROM documents WHERE id = ?",
            (document_id,),
        ).fetchone()
        if row is None:
            return False, None
        connection.execute("DELETE FROM documents WHERE id = ?", (document_id,))
        connection.commit()
    return True, row["file_path"]
