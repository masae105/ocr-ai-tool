import os
import sqlite3
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import psycopg
from psycopg import sql

import database
import db_backend
import document_db


class DatabaseConnectionTests(unittest.TestCase):
    def test_postgres_url_normalization_and_ssl(self):
        url = db_backend._postgres_url("postgres://user:pass@host/db?application_name=test")
        self.assertEqual(urlsplit(url).scheme, "postgresql")
        self.assertEqual(parse_qs(urlsplit(url).query), {
            "application_name": ["test"],
            "sslmode": ["require"],
        })
        explicit = "postgresql://host/db?sslmode=verify-full"
        self.assertEqual(db_backend._postgres_url(explicit), explicit)
        with self.assertRaises(ValueError):
            db_backend._postgres_url("sqlite:///database.db")

    def test_connection_retry_is_limited_to_establishment(self):
        raw_connection = MagicMock()
        with (
            patch.dict(os.environ, {"DATABASE_URL": "postgres://host/db"}),
            patch("db_backend.psycopg.connect", side_effect=[
                psycopg.OperationalError("unavailable"),
                raw_connection,
            ]) as open_connection,
            patch("db_backend.time.sleep") as sleep,
        ):
            connection = db_backend.connect("unused.db")
            connection.execute("SELECT id FROM users WHERE username = ?", ("test",))
        self.assertEqual(open_connection.call_count, 2)
        self.assertEqual(open_connection.call_args.args[0], "postgresql://host/db?sslmode=require")
        self.assertEqual(open_connection.call_args.kwargs["connect_timeout"], 30)
        sleep.assert_called_once_with(1)
        raw_connection.execute.assert_called_once_with(
            "SELECT id FROM users WHERE username = %s", ("test",)
        )

    def test_connection_failure_is_not_hidden(self):
        with (
            patch.dict(os.environ, {"DATABASE_URL": "postgresql://host/db"}),
            patch("db_backend.psycopg.connect", side_effect=psycopg.OperationalError("unavailable")) as opening,
            patch("db_backend.time.sleep"),
            self.assertRaises(psycopg.OperationalError),
        ):
            db_backend.connect("unused.db")
        self.assertEqual(opening.call_count, 2)

    def test_write_failures_are_not_retried(self):
        raw_connection = MagicMock()
        raw_connection.execute.side_effect = psycopg.OperationalError("connection lost")
        with (
            patch.dict(os.environ, {"DATABASE_URL": "postgresql://host/db"}),
            patch("db_backend.psycopg.connect", return_value=raw_connection) as opening,
        ):
            connection = db_backend.connect("unused.db")
            with self.assertRaises(psycopg.OperationalError):
                connection.execute("INSERT INTO documents (filename) VALUES (?)", ("test",))
        opening.assert_called_once()
        raw_connection.execute.assert_called_once()


class DatabaseBehavior:
    def test_document_crud_duplicates_and_dates(self):
        document_db.init_document_db()
        document_db.init_document_db()
        record = {
            "filename": "invoice.pdf",
            "document_type": "invoice",
            "document_date": "2026-01-02",
            "issuer_name": "Vendor",
            "total_amount": 3_000_000_000,
            "details": [{"product_name": "item", "amount": 3_000_000_000}],
        }
        first_id, duplicates = document_db.create_document(record, "stored.pdf")
        self.assertEqual(duplicates, [])
        with document_db._connection() as connection:
            created_at = connection.execute(
                "SELECT created_at FROM documents WHERE id = ?", (first_id,)
            ).fetchone()["created_at"]
        age = datetime.now(timezone.utc).replace(tzinfo=None) - datetime.fromisoformat(created_at)
        self.assertLess(abs(age.total_seconds()), 30)
        second_id, duplicates = document_db.create_document(
            {**record, "issuer_name": " vendor "}, "stored2.pdf"
        )
        self.assertEqual(duplicates, [first_id])
        rows, total = document_db.list_documents("2026-01-01", "2026-01-31")
        self.assertEqual(total, 6_000_000_000)
        self.assertEqual({row["id"] for row in rows}, {first_id, second_id})
        self.assertTrue(all(row["possible_duplicate"] for row in rows))
        self.assertEqual(document_db.get_document_source(first_id)["file_path"], "stored.pdf")
        updated, duplicates = document_db.update_document(
            second_id, {**record, "document_date": "2026-02-01"}, needs_review=True
        )
        self.assertTrue(updated)
        self.assertEqual(duplicates, [])
        rows, total = document_db.list_documents("2026-02-01", "2026-02-28")
        self.assertEqual(total, 3_000_000_000)
        self.assertTrue(rows[0]["needs_review"])
        self.assertEqual(document_db.delete_document(first_id), (True, "stored.pdf"))
        self.assertEqual(document_db.delete_document(first_id), (False, None))
        self.assertEqual(document_db.update_document(first_id, record), (False, []))

    def test_flask_invoice_storage(self):
        database.init_db()
        database.init_db()
        connection = database.get_db()
        try:
            user_id = connection.execute(
                "SELECT id FROM users WHERE username = ?", (database.ADMIN_USERNAME,)
            ).fetchone()["id"]
        finally:
            connection.close()
        database.save_invoice_record(user_id, "invoice.pdf", {
            "会社名": "Vendor",
            "合計金額": 3_000_000_000,
            "明細": [{"商品名": "item", "金額": 3_000_000_000}],
        })
        connection = database.get_db()
        try:
            invoice = connection.execute(
                "SELECT * FROM invoice_records WHERE user_id = ?", (user_id,)
            ).fetchone()
            detail = connection.execute(
                "SELECT * FROM invoice_details WHERE invoice_id = ?", (invoice["id"],)
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(invoice["company_name"], "Vendor")
        self.assertEqual(detail["amount"], 3_000_000_000)
        created_at = invoice["created_at"]
        if isinstance(created_at, str):
            created_at = datetime.fromisoformat(created_at)
        age = datetime.now(timezone.utc).replace(tzinfo=None) - created_at
        self.assertLess(abs(age.total_seconds()), 30)


class SQLiteBehaviorTests(DatabaseBehavior, unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        patches = (
            patch.dict(os.environ, {"DATABASE_URL": ""}),
            patch.object(database, "DATABASE", str(root / "flask.db")),
            patch.object(document_db, "DATA_DIR", root),
            patch.object(document_db, "UPLOADS_DIR", root / "uploads"),
            patch.object(document_db, "DATABASE_PATH", root / "documents.db"),
        )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def test_existing_sqlite_documents_are_migrated(self):
        connection = sqlite3.connect(document_db.DATABASE_PATH)
        try:
            connection.execute(
                "CREATE TABLE documents (id INTEGER PRIMARY KEY, transaction_date TEXT)"
            )
            connection.commit()
        finally:
            connection.close()
        document_db.init_document_db()
        with document_db._connection() as connection:
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(documents)")}
        self.assertTrue({"possible_duplicate", "duplicate_ids_json", "needs_review"} <= columns)


class PostgreSQLBehaviorTests(DatabaseBehavior, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.environ.get("TEST_POSTGRES_URL")
        if not url:
            raise unittest.SkipTest("TEST_POSTGRES_URL is not configured")
        try:
            cls.admin = psycopg.connect(db_backend._postgres_url(url), autocommit=True)
        except psycopg.Error as error:
            raise RuntimeError(
                f"PostgreSQL test connection failed ({type(error).__name__}, "
                f"SQLSTATE {error.sqlstate})"
            ) from None
        cls.addClassCleanup(cls.admin.close)
        cls.schema = "test_" + uuid.uuid4().hex
        cls.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema)))
        cls.addClassCleanup(
            cls.admin.execute,
            sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(cls.schema)),
        )
        parts = urlsplit(url)
        options = urlencode({"options": f"-csearch_path={cls.schema}"})
        query = f"{parts.query}&{options}" if parts.query else options
        cls.url = urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        patches = (
            patch.dict(os.environ, {"DATABASE_URL": self.url}),
            patch.object(document_db, "DATA_DIR", root),
            patch.object(document_db, "UPLOADS_DIR", root / "uploads"),
        )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def _callTestMethod(self, method):
        try:
            super()._callTestMethod(method)
        except psycopg.Error as error:
            raise AssertionError(
                f"PostgreSQL test operation failed ({type(error).__name__}, "
                f"SQLSTATE {error.sqlstate})"
            ) from None
