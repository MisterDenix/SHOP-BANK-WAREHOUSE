import json
import logging
import subprocess
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import boto3
import pymysql
import requests
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s [SHOP] %(message)s")

WAREHOUSE_URL = os.environ["WAREHOUSE_URL"].rstrip("/")
BANK_URL = os.environ["BANK_URL"].rstrip("/")
S3_BUCKET = os.environ["S3_BUCKET"]
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
PRODUCT_PRICE = int(os.getenv("PRODUCT_PRICE", "1000"))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "3.0"))

s3_client = boto3.client("s3", region_name=AWS_REGION)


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


def init_db():
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    order_id VARCHAR(64) PRIMARY KEY,
                    tx_id VARCHAR(64) NOT NULL,
                    user_id VARCHAR(64) NOT NULL,
                    product_id VARCHAR(64) NOT NULL,
                    qty INT NOT NULL,
                    status VARCHAR(16) NOT NULL
                ) ENGINE=InnoDB;
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS tx_log (
                    tx_id VARCHAR(64) PRIMARY KEY,
                    order_id VARCHAR(64) NOT NULL,
                    state VARCHAR(16) NOT NULL,
                    phase2_done TINYINT(1) NOT NULL DEFAULT 0,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                ) ENGINE=InnoDB;
            """)
        conn.commit()
    finally:
        conn.close()


def save_receipt_to_s3(order_id: str, tx_id: str, user: str, product: str, qty: int, amount: int):
    receipt = {
        "order_id": order_id,
        "tx_id": tx_id,
        "user": user,
        "product": product,
        "qty": qty,
        "total_amount": amount,
        "status": "CONFIRMED",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    s3_client.put_object(
        Bucket=S3_BUCKET,
        Key=f"receipts/{order_id}.json",
        Body=json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8"),
        ContentType="application/json",
    )


def try_send_phase2_once(tx_id: str, decision: str) -> bool:
    """Надсилає commit або abort обом учасникам. Повертає True, якщо обидва підтвердили."""
    endpoint = "commit" if decision == "COMMIT" else "abort"
    all_ack = True

    for name, base_url in (("warehouse", WAREHOUSE_URL), ("bank", BANK_URL)):
        try:
            resp = requests.post(f"{base_url}/tx/{tx_id}/{endpoint}", timeout=REQUEST_TIMEOUT)
            if resp.status_code != 200:
                all_ack = False
                logging.warning(f"tx={tx_id} {name} returned {resp.status_code} on {endpoint}")
        except requests.RequestException as exc:
            all_ack = False
            logging.warning(f"tx={tx_id} {name} unreachable on {endpoint}: {exc}")

    if all_ack:
        conn = get_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE tx_log SET phase2_done = 1 WHERE tx_id = %s;", (tx_id,))
            conn.commit()
        finally:
            conn.close()
        logging.info(f"tx={tx_id} Phase 2 ({decision}) acknowledged by all participants")

    return all_ack


def retry_phase2_loop(tx_id: str, decision: str):
    """Фоновий цикл повторної доставки рішення кожні 5 секунд до підтвердження."""
    while not try_send_phase2_once(tx_id, decision):
        time.sleep(5)


def recover_transactions():
    """Відновлення незавершених транзакцій після запуску / перезапуску координатора."""
    conn = get_conn()
    pending_rows = []
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT t.tx_id, t.order_id, t.state, o.user_id, o.product_id, o.qty
                FROM tx_log t
                JOIN orders o ON t.order_id = o.order_id
                WHERE t.phase2_done = 0;
            """)
            pending_rows = cur.fetchall()

            for row in pending_rows:
                tx_id = row["tx_id"]
                order_id = row["order_id"]
                if row["state"] == "STARTED":
                    logging.info(f"[RECOVERY] tx={tx_id} was STARTED without decision -> deciding ABORT")
                    cur.execute("UPDATE tx_log SET state = 'ABORT' WHERE tx_id = %s;", (tx_id,))
                    cur.execute("UPDATE orders SET status = 'FAILED' WHERE order_id = %s;", (order_id,))
                    row["state"] = "ABORT"
                elif row["state"] == "COMMIT":
                    logging.info(f"[RECOVERY] tx={tx_id} was COMMIT -> re-sending commit")
                    cur.execute("UPDATE orders SET status = 'CONFIRMED' WHERE order_id = %s;", (order_id,))
                    try:
                        save_receipt_to_s3(
                            order_id, tx_id, row["user_id"], row["product_id"],
                            row["qty"], row["qty"] * PRODUCT_PRICE
                        )
                    except Exception as exc:
                        logging.warning(f"[RECOVERY] S3 write warning for {order_id}: {exc}")
                elif row["state"] == "ABORT":
                    logging.info(f"[RECOVERY] tx={tx_id} was ABORT -> re-sending abort")
                    cur.execute("UPDATE orders SET status = 'FAILED' WHERE order_id = %s;", (order_id,))
        conn.commit()
    finally:
        conn.close()

    for row in pending_rows:
        threading.Thread(
            target=retry_phase2_loop,
            args=(row["tx_id"], row["state"]),
            daemon=True,
        ).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    recover_transactions()
    yield


app = FastAPI(title="Shop Service (2PC Coordinator)", lifespan=lifespan)


class OrderRequest(BaseModel):
    user: str
    product: str
    qty: int = Field(gt=0)


@app.post("/orders")
def create_order(req: OrderRequest):
    order_id = str(uuid.uuid4())
    tx_id = str(uuid.uuid4())
    total_amount = req.qty * PRODUCT_PRICE

    # Записуємо початок транзакції (STARTED) у журнал tx_log
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO orders (order_id, tx_id, user_id, product_id, qty, status)
                VALUES (%s, %s, %s, %s, %s, 'PENDING');
                """,
                (order_id, tx_id, req.user, req.product, req.qty),
            )
            cur.execute(
                """
                INSERT INTO tx_log (tx_id, order_id, state, phase2_done)
                VALUES (%s, %s, 'STARTED', 0);
                """,
                (tx_id, order_id),
            )
        conn.commit()
    finally:
        conn.close()

    logging.info(f"New order={order_id}, tx={tx_id} state=STARTED (user={req.user}, product={req.product}, qty={req.qty})")

    # Фаза 1: опитування учасників (prepare)
    wh_vote = "ERROR"
    wh_reason = ""
    bank_vote = "ERROR"
    bank_reason = ""

    try:
        r_wh = requests.post(
            f"{WAREHOUSE_URL}/tx/{tx_id}/prepare",
            json={"product": req.product, "qty": req.qty},
            timeout=REQUEST_TIMEOUT,
        )
        if r_wh.status_code == 200:
            data = r_wh.json()
            wh_vote = data.get("vote", "NO")
            wh_reason = data.get("reason", "unknown")
    except requests.RequestException as exc:
        logging.warning(f"tx={tx_id} warehouse prepare failed: {exc}")

    try:
        r_bank = requests.post(
            f"{BANK_URL}/tx/{tx_id}/prepare",
            json={"user": req.user, "amount": total_amount},
            timeout=REQUEST_TIMEOUT,
        )
        if r_bank.status_code == 200:
            data = r_bank.json()
            bank_vote = data.get("vote", "NO")
            bank_reason = data.get("reason", "unknown")
    except requests.RequestException as exc:
        logging.warning(f"tx={tx_id} bank prepare failed: {exc}")

    logging.info(f"tx={tx_id} Phase 1 votes: warehouse={wh_vote}, bank={bank_vote}")

    # Вікно затримки для імітації збою координатора або учасника
    delay = int(os.getenv("DECISION_DELAY", "0"))
    if delay > 0:
        logging.info(f"tx={tx_id} sleeping DECISION_DELAY={delay}s before decision...")
        time.sleep(delay)

    # Прийняття рішення
    decision = "COMMIT" if (wh_vote == "YES" and bank_vote == "YES") else "ABORT"
    order_status = "CONFIRMED" if decision == "COMMIT" else "FAILED"

    # Спершу записуємо рішення в журнал tx_log
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE tx_log SET state = %s WHERE tx_id = %s;", (decision, tx_id))
            cur.execute("UPDATE orders SET status = %s WHERE order_id = %s;", (order_status, order_id))
        conn.commit()
    finally:
        conn.close()

    logging.info(f"tx={tx_id} decision={decision} logged to tx_log")

    if decision == "COMMIT":
        save_receipt_to_s3(order_id, tx_id, req.user, req.product, req.qty, total_amount)

    # Фаза 2: надсилання рішення учасникам; якщо хтось недоступний — повтор у фоні кожні 5 с
    if not try_send_phase2_once(tx_id, decision):
        threading.Thread(
            target=retry_phase2_loop,
            args=(tx_id, decision),
            daemon=True,
        ).start()

    # Повертаємо відповідь клієнту
    if decision == "COMMIT":
        return JSONResponse(
            status_code=201,
            content={"order_id": order_id, "tx_id": tx_id, "status": "CONFIRMED"},
        )

    if wh_vote == "ERROR" or bank_vote == "ERROR":
        return JSONResponse(status_code=503, content={"error": "service_unavailable"})
    if wh_vote == "NO":
        return JSONResponse(status_code=409, content={"error": wh_reason or "out_of_stock"})
    return JSONResponse(status_code=402, content={"error": bank_reason or "insufficient_funds"})


@app.get("/orders/{order_id}")
def get_order(order_id: str):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT order_id, user_id AS user, product_id AS product, qty, status FROM orders WHERE order_id = %s;",
                (order_id,),
            )
            row = cur.fetchone()
            if not row:
                return JSONResponse(status_code=404, content={"error": "order_not_found"})
            return row
    finally:
        conn.close()


@app.get("/state")
def get_state():
    wh_data = requests.get(f"{WAREHOUSE_URL}/state", timeout=REQUEST_TIMEOUT).json()
    bank_data = requests.get(f"{BANK_URL}/state", timeout=REQUEST_TIMEOUT).json()

    counts = {"CONFIRMED": 0, "FAILED": 0, "PENDING": 0}
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT status, COUNT(*) AS cnt FROM orders GROUP BY status;")
            for row in cur.fetchall():
                counts[row["status"]] = row["cnt"]
    finally:
        conn.close()

    return {
        "stock": wh_data.get("stock", {}),
        "balances": bank_data.get("balances", {}),
        "orders": counts,
    }


def read_local_logs(service_name: str, lines: int = 25):
    try:
        output = subprocess.check_output(
            ["journalctl", "-u", service_name, "-n", str(lines), "--no-pager"],
            stderr=subprocess.STDOUT,
            text=True,
        )
        return output.splitlines()
    except Exception as exc:
        return [f"Error reading logs: {exc}"]


@app.get("/logs")
def get_logs(lines: int = 25):
    # Збираємо системні логи (journalctl) з усіх трьох сервісів
    service_logs = {"shop": read_local_logs("shop", lines)}
    for name, base_url in (("warehouse", WAREHOUSE_URL), ("bank", BANK_URL)):
        try:
            r = requests.get(f"{base_url}/logs", params={"lines": lines}, timeout=REQUEST_TIMEOUT)
            service_logs[name] = r.json().get("logs", r.json())
        except requests.RequestException as exc:
            service_logs[name] = [f"Unreachable: {exc}"]

    return service_logs                      


@app.get("/tx-states")
def get_all_tx_states():
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT tx_id, order_id, state, phase2_done FROM tx_log ORDER BY updated_at;")
            rows = cur.fetchall()
    finally:
        conn.close()

    results = []
    for row in rows:
        tx_id = row["tx_id"]
        participants = {}
        for name, base_url in (("warehouse", WAREHOUSE_URL), ("bank", BANK_URL)):
            try:
                resp = requests.get(f"{base_url}/tx/{tx_id}", timeout=REQUEST_TIMEOUT)
                participants[name] = {
                    "status_code": resp.status_code,
                    "body": resp.json(),
                }
            except requests.RequestException as exc:
                participants[name] = {"error": str(exc)}

        results.append({
            "tx_id": tx_id,
            "order_id": row["order_id"],
            "shop_state": row["state"],
            "phase2_done": row["phase2_done"],
            "warehouse": participants["warehouse"],
            "bank": participants["bank"],
        })

    return {"transactions": results}


@app.post("/admin/reset")
def admin_reset():
    requests.post(f"{WAREHOUSE_URL}/reset", timeout=REQUEST_TIMEOUT).raise_for_status()
    requests.post(f"{BANK_URL}/reset", timeout=REQUEST_TIMEOUT).raise_for_status()

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE orders;")
            cur.execute("TRUNCATE TABLE tx_log;")
        conn.commit()
    finally:
        conn.close()

    return {"status": "ok"}