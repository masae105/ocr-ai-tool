import os
from contextlib import closing
from werkzeug.security import generate_password_hash, check_password_hash

from db_backend import PostgresConnection, add_missing_columns, connect, id_column


DATABASE = "database.db"

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "1234")

DEMO_USERNAME = os.environ.get("DEMO_USERNAME", "demo")
DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD", "demo1234")


def get_db():
    return connect(DATABASE)


def init_db():
    with closing(get_db()) as conn:
        integer_type = "BIGINT" if isinstance(conn, PostgresConnection) else "INTEGER"
        timestamp_default = (
            "(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')"
            if isinstance(conn, PostgresConnection)
            else "CURRENT_TIMESTAMP"
        )
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS users (
                id {id_column(conn)},
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL
            )
        """)

        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS invoice_records (
                id {id_column(conn)},
                user_id {integer_type} NOT NULL,
                filename TEXT,
                company_name TEXT,
                invoice_date TEXT,
                total_amount {integer_type},
                amount_check TEXT,
                document_type TEXT,
                ai_status TEXT,
                ai_severity TEXT,
                ai_issues TEXT,
                ai_recommendation TEXT,
                created_at TIMESTAMP DEFAULT {timestamp_default},
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)

        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS invoice_details (
                id {id_column(conn)},
                invoice_id {integer_type} NOT NULL,
                product_name TEXT,
                amount {integer_type},
                FOREIGN KEY (invoice_id) REFERENCES invoice_records(id)
            )
        """)

        add_missing_columns(conn, "invoice_records", {
            "ai_issues": "TEXT",
            "ai_recommendation": "TEXT",
        })

        # 管理者ユーザーが存在しない場合は作成
        user = conn.execute(
            "SELECT id FROM users WHERE username = ?",
            (ADMIN_USERNAME,)
        ).fetchone()

        if user is None:
            password_hash = generate_password_hash(ADMIN_PASSWORD)

            conn.execute(
                "INSERT INTO users (username, password) VALUES (?, ?)",
                (ADMIN_USERNAME, password_hash)
            )

            # デモユーザーが存在しない場合は作成
            demo_user = conn.execute(
                "SELECT id FROM users WHERE username = ?",
                (DEMO_USERNAME,)
            ).fetchone()

            if demo_user is None:
                demo_password_hash = generate_password_hash(DEMO_PASSWORD)

                conn.execute(
                    "INSERT INTO users (username, password) VALUES (?, ?)",
                    (DEMO_USERNAME, demo_password_hash)
                )

        conn.commit()


def create_user(username, password):
    with closing(get_db()) as conn:
        password_hash = generate_password_hash(password)

        conn.execute(
            "INSERT INTO users (username, password) VALUES (?, ?)",
            (username, password_hash)
        )

        conn.commit()


def update_password(username, password):
    with closing(get_db()) as conn:
        password_hash = generate_password_hash(password)

        conn.execute(
            """
            UPDATE users
            SET password = ?
            WHERE username = ?
            """,
            (password_hash, username)
        )

        conn.commit()


def save_invoice_record(
    user_id,
    filename,
    data
):
    ai_result = data.get("ai_result", {})

    issues = ai_result.get("issues", [])

    if isinstance(issues, list):
        issues = "\n".join(issues)

    query = """
        INSERT INTO invoice_records (
            user_id,
            filename,
            company_name,
            invoice_date,
            total_amount,
            amount_check,
            document_type,
            ai_status,
            ai_severity,
            ai_issues,
            ai_recommendation
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    with closing(get_db()) as conn:
        if isinstance(conn, PostgresConnection):
            query += " RETURNING id"
        cursor = conn.execute(query, (
            user_id,
            filename,
            data.get("会社名", ""),
            data.get("請求日", ""),
            data.get("合計金額", 0),
            data.get("金額チェック", ""),
            data.get("書類タイプ", ""),
            ai_result.get("status", ""),
            ai_result.get("severity", ""),
            issues,
            ai_result.get("recommendation", "")
        ))

        invoice_id = (
            cursor.fetchone()["id"]
            if isinstance(conn, PostgresConnection)
            else cursor.lastrowid
        )

        for item in data.get("明細", []):
            conn.execute("""
                INSERT INTO invoice_details (
                    invoice_id,
                    product_name,
                    amount
                )
                VALUES (?, ?, ?)
            """, (
                invoice_id,
                item.get("商品名", ""),
                item.get("金額", 0)
            ))

        conn.commit()


if __name__ == "__main__":
    init_db()

    conn = get_db()

    records = conn.execute("""
        SELECT
            id,
            user_id,
            filename,
            company_name,
            invoice_date,
            total_amount,
            amount_check,
            document_type,
            ai_status,
            ai_severity,
            ai_issues,
            ai_recommendation,
            created_at
        FROM invoice_records
        ORDER BY id DESC
    """).fetchall()

    print("===== 解析履歴 =====")

    for record in records:
        print(
            record["id"],
            record["user_id"],
            record["filename"],
            record["company_name"],
            record["invoice_date"],
            record["total_amount"],
            record["amount_check"],
            record["document_type"],
            record["ai_status"],
            record["ai_severity"],
            record["ai_issues"],
            record["ai_recommendation"],
            record["created_at"]
        )

    conn.close()
    if __name__ == "__main__":
        init_db()

        conn = get_db()