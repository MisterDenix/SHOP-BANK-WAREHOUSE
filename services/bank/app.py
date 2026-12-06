import logging
import subprocess
import os
from contextlib import asynccontextmanager

import pymysql
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s [BANK] %(message)s")

INITIAL_BALANCE = int(os.getenv("INITIAL_BALANCE", "1500"))
INITIAL_USERS_COUNT = int(os.getenv("INITIAL_USERS_COUNT", "20"))


def get_conn():
    return pymysql.connect(
        host=os.environ["DB_HOST"],
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASS"],
        database=os.environ["DB_NAME"],
        autocommit=False,
        cursorclass=pymysql.cursors.DictCursor,
    )


def seed_accounts(cur):
    users = [(f"u{i}", INITIAL_BALANCE) for i in range(1, INITIAL_USERS_COUNT + 1)]
    cur.executemany(
        "INSERT INTO accounts (user_id, balance) VALUES (%s, %s);",
        users,
    )


def init_db():
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS accounts (
                    user_id VARCHAR(64) PRIMARY KEY,
                    balance INT NOT NULL CHECK (balance >= 0)
                ) ENGINE=InnoDB;
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS tx_records (
                    tx_id VARCHAR(64) PRIMARY KEY,
                    user_id VARCHAR(64) NOT NULL,
                    amount INT NOT NULL,
                    state VARCHAR(16) NOT NULL
                ) ENGINE=InnoDB;
            """)
            cur.execute("SELECT COUNT(*) AS cnt FROM accounts;")
            if cur.fetchone()["cnt"] == 0:
                seed_accounts(cur)
        conn.commit()
    finally:
        conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Bank Service (2PC Participant)", lifespan=lifespan)


class PrepareBankRequest(BaseModel):
    user: str
    amount: int = Field(gt=0)


@app.post("/tx/{tx_id}/prepare")
def prepare(tx_id: str, req: PrepareBankRequest):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM tx_records WHERE tx_id = %s FOR UPDATE;", (tx_id,))
            existing = cur.fetchone()
            if existing:
                conn.commit()
                if existing["state"] in ("PREPARED", "COMMITTED"):
                    return {"vote": "YES"}
                return {"vote": "NO", "reason": "insufficient_funds"}

            # Атомарне утримання коштів на рахунку
            cur.execute(
                """
                UPDATE accounts
                SET balance = balance - %s
                WHERE user_id = %s AND balance >= %s;
                """,
                (req.amount, req.user, req.amount),
            )

            if cur.rowcount == 0:
                cur.execute(
                    """
                    INSERT INTO tx_records (tx_id, user_id, amount, state)
                    VALUES (%s, %s, %s, 'ABORTED');
                    """,
                    (tx_id, req.user, req.amount),
                )
                conn.commit()
                logging.info(f"tx={tx_id} PREPARE -> NO (insufficient_funds)")
                return {"vote": "NO", "reason": "insufficient_funds"}

            cur.execute(
                """
                INSERT INTO tx_records (tx_id, user_id, amount, state)
                VALUES (%s, %s, %s, 'PREPARED');
                """,
                (tx_id, req.user, req.amount),
            )
        conn.commit()
        logging.info(f"tx={tx_id} PREPARE -> YES (user={req.user}, amount={req.amount})")
        return {"vote": "YES"}
    except pymysql.MySQLError:
        conn.rollback()
        return {"vote": "NO", "reason": "insufficient_funds"}
    finally:
        conn.close()


@app.post("/tx/{tx_id}/commit")
def commit_tx(tx_id: str):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM tx_records WHERE tx_id = %s FOR UPDATE;", (tx_id,))
            row = cur.fetchone()
            if not row:
                conn.rollback()
                return JSONResponse(status_code=404, content={"error": "unknown_tx"})

            if row["state"] == "PREPARED":
                cur.execute(
                    "UPDATE tx_records SET state = 'COMMITTED' WHERE tx_id = %s;",
                    (tx_id,),
                )
                logging.info(f"tx={tx_id} COMMIT -> COMMITTED")

            cur.execute("SELECT state FROM tx_records WHERE tx_id = %s;", (tx_id,))
            state = cur.fetchone()["state"]
        conn.commit()
        return {"state": state}
    finally:
        conn.close()


@app.post("/tx/{tx_id}/abort")
def abort_tx(tx_id: str):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, amount, state FROM tx_records WHERE tx_id = %s FOR UPDATE;",
                (tx_id,),
            )
            row = cur.fetchone()
            if not row:
                cur.execute(
                    """
                    INSERT INTO tx_records (tx_id, user_id, amount, state)
                    VALUES (%s, '', 0, 'ABORTED');
                    """,
                    (tx_id,),
                )
                conn.commit()
                return {"state": "ABORTED"}

            if row["state"] == "PREPARED":
                cur.execute(
                    "UPDATE accounts SET balance = balance + %s WHERE user_id = %s;",
                    (row["amount"], row["user_id"]),
                )
                cur.execute(
                    "UPDATE tx_records SET state = 'ABORTED' WHERE tx_id = %s;",
                    (tx_id,),
                )
                logging.info(f"tx={tx_id} ABORT -> ABORTED (refunded={row['amount']})")

            cur.execute("SELECT state FROM tx_records WHERE tx_id = %s;", (tx_id,))
            state = cur.fetchone()["state"]
        conn.commit()
        return {"state": state}
    finally:
        conn.close()


@app.get("/tx/{tx_id}")
def get_tx(tx_id: str):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM tx_records WHERE tx_id = %s;", (tx_id,))
            row = cur.fetchone()
            if not row:
                return JSONResponse(status_code=404, content={"error": "unknown_tx"})
            return {"state": row["state"]}
    finally:
        conn.close()


@app.get("/state")
def get_state():
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, balance FROM accounts ORDER BY user_id;")
            balances = {row["user_id"]: row["balance"] for row in cur.fetchall()}
        return {"balances": balances}
    finally:
        conn.close()


@app.get("/logs")
def get_service_logs(lines: int = 25):
    try:
        output = subprocess.check_output(
            ["journalctl", "-u", "warehouse", "-n", str(lines), "--no-pager"],
            stderr=subprocess.STDOUT,
            text=True,
        )
        return {"logs": output.splitlines()}
    except Exception as exc:
        return {"error": str(exc)}


@app.post("/reset")
def reset():
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE tx_records;")
            cur.execute("TRUNCATE TABLE accounts;")
            seed_accounts(cur)
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()