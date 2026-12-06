import os
import time
from contextlib import asynccontextmanager

import pymysql
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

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
                    balance INT NOT NULL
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


app = FastAPI(title="Bank Service (Naive)", lifespan=lifespan)


class ChargeRequest(BaseModel):
    user: str
    amount: int = Field(gt=0)


@app.post("/charge")
def charge(req: ChargeRequest):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # 1. Окреме читання балансу
            cur.execute(
                "SELECT balance FROM accounts WHERE user_id = %s;",
                (req.user,),
            )
            row = cur.fetchone()
            if not row or row["balance"] < req.amount:
                conn.rollback()
                return JSONResponse(status_code=402, content={"error": "insufficient_funds"})

            # 2. Штучна пауза, під час якої паралельний запит теж бачить достатній баланс
            time.sleep(0.2)

            # 3. Окреме списання коштів
            cur.execute(
                "UPDATE accounts SET balance = balance - %s WHERE user_id = %s;",
                (req.amount, req.user),
            )

            cur.execute(
                "SELECT balance FROM accounts WHERE user_id = %s;",
                (req.user,),
            )
            new_balance = cur.fetchone()["balance"]
        conn.commit()
        return {"status": "charged", "user": req.user, "balance": new_balance}
    except pymysql.MySQLError:
        conn.rollback()
        return JSONResponse(status_code=402, content={"error": "insufficient_funds"})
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


@app.post("/reset")
def reset():
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE accounts;")
            seed_accounts(cur)
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()