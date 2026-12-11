from datetime import datetime, timezone
from enum import Enum
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

app = FastAPI(title="Meridian Order Service v2", version="0.1.0")

# ---------- in-memory "database" ----------
CATALOG = {"SNK-WHT-42": 4999, "TEE-BLK-M": 799, "CAP-RED": 499}
ORDERS: dict[int, dict] = {}
next_id = 104223


# ---------- models ----------
class Channel(str, Enum):
    website = "website"
    cartwave = "cartwave"
    pressshop = "pressshop"
    alpenmarkt = "alpenmarkt"


class Address(BaseModel):
    line1: str = Field(min_length=3, max_length=200)
    city: str = Field(min_length=2)
    pincode: str = Field(pattern=r"^[1-9][0-9]{5}$")


class OrderItem(BaseModel):
    sku: str
    quantity: int = Field(gt=0, le=10)


class OrderCreate(BaseModel):
    customer_email: EmailStr
    channel: Channel
    items: list[OrderItem] = Field(min_length=1)
    shipping_address: Address

    @field_validator("items")
    @classmethod
    def no_duplicate_skus(cls, items):
        skus = [i.sku for i in items]
        if len(skus) != len(set(skus)):
            raise ValueError("same SKU appears twice; send one line with a higher quantity")
        return items


class AddressUpdate(BaseModel):
    shipping_address: Address


class OrderOut(BaseModel):
    order_id: int
    status: str
    channel: Channel
    customer_email: EmailStr
    items: list[OrderItem]
    shipping_address: Address
    total: int
    created_at: datetime


# ---------- one error format ----------
class OrderNotFound(Exception):
    def __init__(self, order_id: int):
        self.order_id = order_id


def error_body(code: str, message: str, details=None):
    body = {"error": {"code": code, "message": message, "request_id": f"req_{uuid4().hex[:6]}"}}
    if details is not None:
        body["error"]["details"] = details
    return body


@app.exception_handler(OrderNotFound)
def order_not_found_handler(request: Request, exc: OrderNotFound):
    return JSONResponse(status_code=404, content=error_body("ORDER_NOT_FOUND", f"No order with ID {exc.order_id}"))


CODES = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 409: "CONFLICT", 422: "UNPROCESSABLE"}


@app.exception_handler(StarletteHTTPException)
def http_exception_handler(request: Request, exc: StarletteHTTPException):
    code = CODES.get(exc.status_code, "HTTP_ERROR")
    return JSONResponse(status_code=exc.status_code, content=error_body(code, str(exc.detail)))


@app.exception_handler(RequestValidationError)
def validation_handler(request: Request, exc: RequestValidationError):
    details = [{"field": ".".join(str(p) for p in e["loc"]), "problem": e["msg"]} for e in exc.errors()]
    return JSONResponse(status_code=422, content=error_body("VALIDATION_FAILED", "Request has invalid fields", details))


def get_or_404(order_id: int) -> dict:
    order = ORDERS.get(order_id)
    if order is None:
        raise OrderNotFound(order_id)
    return order


# ---------- endpoints ----------
@app.get("/")
def hello():
    return {"message": "Hello, Meridian!"}


@app.post("/v1/orders", response_model=OrderOut, status_code=201)
def create_order(order: OrderCreate):
    global next_id
    unknown = [i.sku for i in order.items if i.sku not in CATALOG]
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown SKU: {unknown[0]}")
    total = sum(CATALOG[i.sku] * i.quantity for i in order.items)
    record = {
        "order_id": next_id,
        "status": "placed",
        **order.model_dump(),
        "total": total,
        "created_at": datetime.now(timezone.utc),
        "fraud_score": 0.12,
        "internal_note": "VIP customer, check stock manually",
    }
    ORDERS[next_id] = record
    next_id += 1
    return record


@app.get("/v1/orders", response_model=list[OrderOut])
def list_orders(
    status: str | None = None,
    channel: Channel | None = None,
    limit: int = Query(default=20, ge=1, le=100),
):
    result = list(ORDERS.values())
    if status:
        result = [o for o in result if o["status"] == status]
    if channel:
        result = [o for o in result if o["channel"] == channel]
    return result[:limit]


@app.get("/v1/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int):
    return get_or_404(order_id)


@app.get("/v1/orders/{order_id}/items", response_model=list[OrderItem])
def get_order_items(order_id: int):
    return get_or_404(order_id)["items"]


@app.patch("/v1/orders/{order_id}", response_model=OrderOut)
def update_address(order_id: int, update: AddressUpdate):
    order = get_or_404(order_id)
    if order["status"] != "placed":
        raise HTTPException(status_code=409, detail="Address can be changed only while the order is placed")
    order["shipping_address"] = update.shipping_address.model_dump()
    return order


@app.post("/v1/orders/{order_id}/cancel", response_model=OrderOut)
def cancel_order(order_id: int):
    order = get_or_404(order_id)
    if order["status"] == "shipped":
        raise HTTPException(status_code=409, detail="Order already shipped; cannot cancel")
    order["status"] = "cancelled"
    return order


@app.delete("/v1/orders/{order_id}", status_code=204)
def delete_order(order_id: int):
    get_or_404(order_id)
    del ORDERS[order_id]
