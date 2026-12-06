import json
import os
import time
import uuid
from contextlib import asynccontextmanager

import boto3
import pymysql
import requests
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

WAREHOUSE_URL = os.getenv("WAREHOUSE_URL")
BANK_URL = os.getenv("BANK_URL")
S3_BUCKET = os.getenv("S3_BUCKET", "")
AWS_REGION = os.getenv("AWS_DEFAULT_REGION", "us-east-1")
PRODUCT_PRICE = int(os.getenv("PRODUCT_PRICE", "1000"))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "3.0"))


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
                    user_id VARCHAR(64) NOT NULL,
                    product_id VARCHAR(64) NOT NULL,
                    qty INT NOT NULL,
                    status VARCHAR(16) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                ) ENGINE=InnoDB;
            """)
        conn.commit()
    finally:
        conn.close()


def update_order_status(order_id: str, status: str):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE orders SET status = %s WHERE order_id = %s;",
                (status, order_id),
            )
        conn.commit()
    finally:
        conn.close()


def release_warehouse_stock(order_id: str):
    for _ in range(3):
        try:
            resp = requests.post(
                f"{WAREHOUSE_URL}/release",
                json={"order_id": order_id},
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code < 500:
                return
        except requests.RequestException:
            time.sleep(0.2)


def upload_receipt_to_s3(order_data: dict):
    if not S3_BUCKET:
        return
    s3 = boto3.client("s3", region_name=AWS_REGION)
    key = f"receipts/{order_data['order_id']}.json"
    s3.put_object(
        Bucket=S3_BUCKET,
        Key=key,
        Body=json.dumps(order_data, ensure_ascii=False, indent=2).encode("utf-8"),
        ContentType="application/json",
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Shop Service (Level 1)", lifespan=lifespan)


class OrderRequest(BaseModel):
    user: str
    product: str
    qty: int = Field(gt=0)


@app.post("/orders")
def create_order(order: OrderRequest):
    order_id = str(uuid.uuid4())
    total_amount = order.qty * PRODUCT_PRICE

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO orders (order_id, user_id, product_id, qty, status)
                VALUES (%s, %s, %s, %s, 'PENDING');
                """,
                (order_id, order.user, order.product, order.qty),
            )
        conn.commit()
    finally:
        conn.close()

    # 1. Просимо Склад зарезервувати товар
    try:
        w_resp = requests.post(
            f"{WAREHOUSE_URL}/reserve",
            json={"order_id": order_id, "product": order.product, "qty": order.qty},
            timeout=REQUEST_TIMEOUT,
        )
        if w_resp.status_code == 409:
            update_order_status(order_id, "FAILED")
            return JSONResponse(status_code=409, content={"error": "out_of_stock"})
        if w_resp.status_code != 200:
            raise requests.RequestException("Warehouse error")
    except requests.RequestException:
        update_order_status(order_id, "FAILED")
        return JSONResponse(status_code=503, content={"error": "service_unavailable"})

    # 2. Просимо Банк списати гроші
    try:
        b_resp = requests.post(
            f"{BANK_URL}/charge",
            json={"user": order.user, "amount": total_amount},
            timeout=REQUEST_TIMEOUT,
        )
        if b_resp.status_code == 402:
            release_warehouse_stock(order_id)
            update_order_status(order_id, "FAILED")
            return JSONResponse(status_code=402, content={"error": "insufficient_funds"})
        if b_resp.status_code != 200:
            raise requests.RequestException("Bank error")
    except requests.RequestException:
        release_warehouse_stock(order_id)
        update_order_status(order_id, "FAILED")
        return JSONResponse(status_code=503, content={"error": "service_unavailable"})

    # 3. Записуємо замовлення зі статусом CONFIRMED у свою базу та чек у S3
    update_order_status(order_id, "CONFIRMED")

    try:
        upload_receipt_to_s3(
            {
                "order_id": order_id,
                "user": order.user,
                "product": order.product,
                "qty": order.qty,
                "total_amount": total_amount,
                "status": "CONFIRMED",
            }
        )
    except Exception:
        pass

    # 4. Повертаємо покупцю 201
    return JSONResponse(
        status_code=201,
        content={"order_id": order_id, "status": "CONFIRMED"},
    )


@app.get("/orders/{order_id}")
def get_order(order_id: str):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT order_id, user_id, product_id, qty, status
                FROM orders
                WHERE order_id = %s;
                """,
                (order_id,),
            )
            row = cur.fetchone()
    finally:
        conn.close()

    if not row:
        return JSONResponse(status_code=404, content={"error": "order_not_found"})

    return {
        "order_id": row["order_id"],
        "user": row["user_id"],
        "product": row["product_id"],
        "qty": row["qty"],
        "status": row["status"],
    }


@app.get("/state")
def get_state():
    try:
        w_resp = requests.get(f"{WAREHOUSE_URL}/state", timeout=REQUEST_TIMEOUT)
        b_resp = requests.get(f"{BANK_URL}/state", timeout=REQUEST_TIMEOUT)
        w_resp.raise_for_status()
        b_resp.raise_for_status()
    except requests.RequestException:
        return JSONResponse(status_code=503, content={"error": "service_unavailable"})

    orders_summary = {"CONFIRMED": 0, "FAILED": 0, "PENDING": 0}
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT status, COUNT(*) AS cnt FROM orders GROUP BY status;")
            for row in cur.fetchall():
                st = row["status"]
                if st in orders_summary:
                    orders_summary[st] = row["cnt"]
    finally:
        conn.close()

    return {
        "stock": w_resp.json().get("stock", {}),
        "balances": b_resp.json().get("balances", {}),
        "orders": orders_summary,
    }


@app.post("/admin/reset")
def admin_reset():
    try:
        w_resp = requests.post(f"{WAREHOUSE_URL}/reset", timeout=REQUEST_TIMEOUT)
        b_resp = requests.post(f"{BANK_URL}/reset", timeout=REQUEST_TIMEOUT)
        w_resp.raise_for_status()
        b_resp.raise_for_status()
    except requests.RequestException:
        return JSONResponse(status_code=503, content={"error": "service_unavailable"})

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE orders;")
        conn.commit()
    finally:
        conn.close()

    return {"status": "ok"}