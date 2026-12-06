import os
from contextlib import asynccontextmanager

import pymysql
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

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
                CREATE TABLE IF NOT EXISTS reservations (
                    order_id VARCHAR(64) PRIMARY KEY,
                    product_id VARCHAR(64) NOT NULL,
                    qty INT NOT NULL,
                    status VARCHAR(16) NOT NULL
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


app = FastAPI(title="Warehouse Service (Level 1)", lifespan=lifespan)


class ReserveRequest(BaseModel):
    order_id: str
    product: str
    qty: int = Field(gt=0)


class ReleaseRequest(BaseModel):
    order_id: str


@app.post("/reserve")
def reserve(req: ReserveRequest):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # Атомарна перевірка та списання на боці БД
            cur.execute(
                """
                UPDATE products
                SET stock = stock - %s
                WHERE product_id = %s AND stock >= %s;
                """,
                (req.qty, req.product, req.qty),
            )

            if cur.rowcount == 0:
                conn.rollback()
                return JSONResponse(
                    status_code=409,
                    content={"error": "out_of_stock"},
                )

            cur.execute(
                """
                INSERT INTO reservations (order_id, product_id, qty, status)
                VALUES (%s, %s, %s, 'RESERVED');
                """,
                (req.order_id, req.product, req.qty),
            )
        conn.commit()
        return {"status": "reserved", "order_id": req.order_id}
    except pymysql.MySQLError:
        conn.rollback()
        return JSONResponse(status_code=409, content={"error": "out_of_stock"})
    finally:
        conn.close()


@app.post("/release")
def release(req: ReleaseRequest):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # Атомарно переводимо резерв у RELEASED лише один раз
            cur.execute(
                """
                UPDATE reservations
                SET status = 'RELEASED'
                WHERE order_id = %s AND status = 'RESERVED';
                """,
                (req.order_id,),
            )

            if cur.rowcount > 0:
                cur.execute(
                    "SELECT product_id, qty FROM reservations WHERE order_id = %s;",
                    (req.order_id,),
                )
                res = cur.fetchone()
                cur.execute(
                    "UPDATE products SET stock = stock + %s WHERE product_id = %s;",
                    (res["qty"], res["product_id"]),
                )
        conn.commit()
        return {"status": "released", "order_id": req.order_id}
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


@app.post("/reset")
def reset():
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE reservations;")
            cur.execute("TRUNCATE TABLE products;")
            seed_products(cur)
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()