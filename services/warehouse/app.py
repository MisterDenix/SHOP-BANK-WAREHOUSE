import logging
import os
from contextlib import asynccontextmanager
import subprocess

import pymysql
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s [WAREHOUSE] %(message)s")

INITIAL_PRODUCT_ID = os.getenv("INITIAL_PRODUCT_ID", "p1")
INITIAL_PRODUCT_NAME = os.getenv("INITIAL_PRODUCT_NAME", "Зарядна станція")
INITIAL_STOCK = int(os.getenv("INITIAL_STOCK", "10"))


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


def seed_products(cur):
    cur.execute(
        "INSERT INTO products (product_id, name, stock) VALUES (%s, %s, %s);",
        (INITIAL_PRODUCT_ID, INITIAL_PRODUCT_NAME, INITIAL_STOCK),
    )


def init_db():
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    product_id VARCHAR(64) PRIMARY KEY,
                    name VARCHAR(128) NOT NULL,
                    stock INT NOT NULL CHECK (stock >= 0)
                ) ENGINE=InnoDB;
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS tx_records (
                    tx_id VARCHAR(64) PRIMARY KEY,
                    product_id VARCHAR(64) NOT NULL,
                    qty INT NOT NULL,
                    state VARCHAR(16) NOT NULL
                ) ENGINE=InnoDB;
            """)
            cur.execute("SELECT COUNT(*) AS cnt FROM products;")
            if cur.fetchone()["cnt"] == 0:
                seed_products(cur)
        conn.commit()
    finally:
        conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Warehouse Service (2PC Participant)", lifespan=lifespan)


class PrepareWarehouseRequest(BaseModel):
    product: str
    qty: int = Field(gt=0)


@app.post("/tx/{tx_id}/prepare")
def prepare(tx_id: str, req: PrepareWarehouseRequest):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # Перевірка ідемпотентності на випадок повторного запиту
            cur.execute("SELECT state FROM tx_records WHERE tx_id = %s FOR UPDATE;", (tx_id,))
            existing = cur.fetchone()
            if existing:
                conn.commit()
                if existing["state"] in ("PREPARED", "COMMITTED"):
                    return {"vote": "YES"}
                return {"vote": "NO", "reason": "out_of_stock"}

            # Атомарне утримання товару
            cur.execute(
                """
                UPDATE products
                SET stock = stock - %s
                WHERE product_id = %s AND stock >= %s;
                """,
                (req.qty, req.product, req.qty),
            )

            if cur.rowcount == 0:
                cur.execute(
                    """
                    INSERT INTO tx_records (tx_id, product_id, qty, state)
                    VALUES (%s, %s, %s, 'ABORTED');
                    """,
                    (tx_id, req.product, req.qty),
                )
                conn.commit()
                logging.info(f"tx={tx_id} PREPARE -> NO (out_of_stock)")
                return {"vote": "NO", "reason": "out_of_stock"}

            cur.execute(
                """
                INSERT INTO tx_records (tx_id, product_id, qty, state)
                VALUES (%s, %s, %s, 'PREPARED');
                """,
                (tx_id, req.product, req.qty),
            )
        conn.commit()
        logging.info(f"tx={tx_id} PREPARE -> YES (product={req.product}, qty={req.qty})")
        return {"vote": "YES"}
    except pymysql.MySQLError:
        conn.rollback()
        return {"vote": "NO", "reason": "out_of_stock"}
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
                "SELECT product_id, qty, state FROM tx_records WHERE tx_id = %s FOR UPDATE;",
                (tx_id,),
            )
            row = cur.fetchone()
            if not row:
                # Якщо учасник не бачив prepare, фіксуємо ABORTED, щоб повторні запити були ідемпотентними
                cur.execute(
                    """
                    INSERT INTO tx_records (tx_id, product_id, qty, state)
                    VALUES (%s, '', 0, 'ABORTED');
                    """,
                    (tx_id,),
                )
                conn.commit()
                return {"state": "ABORTED"}

            if row["state"] == "PREPARED":
                cur.execute(
                    "UPDATE products SET stock = stock + %s WHERE product_id = %s;",
                    (row["qty"], row["product_id"]),
                )
                cur.execute(
                    "UPDATE tx_records SET state = 'ABORTED' WHERE tx_id = %s;",
                    (tx_id,),
                )
                logging.info(f"tx={tx_id} ABORT -> ABORTED (restored qty={row['qty']})")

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
            cur.execute("SELECT product_id, stock FROM products ORDER BY product_id;")
            stock = {row["product_id"]: row["stock"] for row in cur.fetchall()}
        return {"stock": stock}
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
            cur.execute("TRUNCATE TABLE products;")
            seed_products(cur)
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()