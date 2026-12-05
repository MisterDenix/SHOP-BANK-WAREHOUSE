import os
from contextlib import asynccontextmanager

import pymysql
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field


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
        "INSERT INTO products (name, stock) VALUES ( %s, %s);",
        (INITIAL_PRODUCT_NAME, INITIAL_STOCK),
    )


def init_db():
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    product_id INT AUTO_INCREMENT PRIMARY KEY,
                    name VARCHAR(128) NOT NULL,
                    stock INT NOT NULL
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


class DeductRequest(BaseModel):
    product: str
    qty: int = Field(gt=0)


@app.post("/deduct")
def deduct(req: DeductRequest):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT stock FROM products WHERE product_id = %s;",
                (req.product,),
            )
            row = cur.fetchone()

            if not row or row["stock"] < req.qty:
                conn.rollback()
                return JSONResponse(
                    status_code=409,
                    content={"error": "out_of_stock"},
                )

            new_stock = row["stock"] - req.qty
            cur.execute(
                "UPDATE products SET stock = %s WHERE product_id = %s;",
                (new_stock, req.product),
            )
        conn.commit()
        return {"status": "deducted", "product": req.product, "stock": new_stock}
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
            cur.execute("TRUNCATE TABLE products;")
            seed_products(cur)
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()