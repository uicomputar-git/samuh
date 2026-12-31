"""Run the Flask app and perform small, non-destructive SQLite schema upgrades."""
import sqlite3
from config import DATABASE_FILE
from app import app, db


def migrate_sqlite_schema():
    DATABASE_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not DATABASE_FILE.exists():
        return

    conn = sqlite3.connect(str(DATABASE_FILE))
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}

        # Upgrade old one-auction-per-month structure to numbered rounds.
        if "auction_round" in tables:
            cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(auction_round)"
            ).fetchall()}
            if "round_no" not in cols:
                conn.execute("""
                    CREATE TABLE auction_round_new (
                        id INTEGER NOT NULL PRIMARY KEY,
                        scheme_id INTEGER NOT NULL,
                        period VARCHAR(7) NOT NULL,
                        round_no INTEGER NOT NULL DEFAULT 1,
                        status VARCHAR(15),
                        opened_at DATETIME,
                        closed_at DATETIME,
                        FOREIGN KEY(scheme_id) REFERENCES chit_fund_scheme(id),
                        CONSTRAINT uq_auction_scheme_period_round
                            UNIQUE(scheme_id, period, round_no)
                    )
                """)
                conn.execute("""
                    INSERT INTO auction_round_new
                        (id, scheme_id, period, round_no, status, opened_at, closed_at)
                    SELECT id, scheme_id, period, 1, status, opened_at, closed_at
                    FROM auction_round
                """)
                conn.execute("DROP TABLE auction_round")
                conn.execute("ALTER TABLE auction_round_new RENAME TO auction_round")

        # Add the total scheme amount and backfill existing schemes from
        # monthly installment × duration, preserving their existing values.
        if "chit_fund_scheme" in tables:
            scheme_cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(chit_fund_scheme)"
            ).fetchall()}
            if "total_scheme_amount" not in scheme_cols:
                conn.execute(
                    "ALTER TABLE chit_fund_scheme "
                    "ADD COLUMN total_scheme_amount NUMERIC(14, 2) NOT NULL DEFAULT 0"
                )
            conn.execute("""
                UPDATE chit_fund_scheme
                SET total_scheme_amount = monthly_installment * duration_months
                WHERE total_scheme_amount IS NULL OR total_scheme_amount = 0
            """)

        # Add bid edit timestamp while preserving the original bid timestamp.
        if "bid" in tables:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(bid)").fetchall()}
            if "updated_at" not in cols:
                conn.execute("ALTER TABLE bid ADD COLUMN updated_at DATETIME")
                conn.execute("UPDATE bid SET updated_at = created_at WHERE updated_at IS NULL")

        # Add an idempotency key for each member's interest credit period.
        if "interest_transaction" in tables:
            cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(interest_transaction)"
            ).fetchall()}
            if "period_key" not in cols:
                conn.execute(
                    "ALTER TABLE interest_transaction "
                    "ADD COLUMN period_key VARCHAR(30) NOT NULL DEFAULT 'legacy'"
                )
                conn.execute(
                    "UPDATE interest_transaction SET period_key = 'legacy-' || id"
                )
            conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uq_interest_member_period
                ON interest_transaction(member_id, period_key)
            """)

        # Store the provisional highest bid on the auction so Admin can
        # reopen/close the exact same auction before approving its winner.
        if "auction_round" in tables:
            auction_cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(auction_round)"
            ).fetchall()}
            if "selected_bid_id" not in auction_cols:
                conn.execute("ALTER TABLE auction_round ADD COLUMN selected_bid_id INTEGER")

        # Store the scheduled bidding end date/time for each auction.
        if "auction_round" in tables:
            auction_cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(auction_round)"
            ).fetchall()}
            if "ends_at" not in auction_cols:
                conn.execute("ALTER TABLE auction_round ADD COLUMN ends_at DATETIME")

        # Record the actual settlement timestamp for payment records.
        if "payment" in tables:
            payment_cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(payment)"
            ).fetchall()}
            if "settled_at" not in payment_cols:
                conn.execute("ALTER TABLE payment ADD COLUMN settled_at DATETIME")
                conn.execute("""
                    UPDATE payment
                    SET settled_at = created_at
                    WHERE status = 'paid' AND settled_at IS NULL
                """)

        # Each installment becomes payable only after its auction closes.
        if "installment" in tables:
            installment_cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(installment)"
            ).fetchall()}
            if "payment_deadline" not in installment_cols:
                conn.execute("ALTER TABLE installment ADD COLUMN payment_deadline DATETIME")

        conn.commit()
        conn.execute("PRAGMA foreign_keys=ON")
    finally:
        conn.close()


if __name__ == "__main__":
    migrate_sqlite_schema()
    with app.app_context():
        db.create_all()
    app.run(host="127.0.0.1", port=5000, debug=True)
