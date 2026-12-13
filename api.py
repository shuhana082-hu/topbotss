"""রিসেলার API (v1)। হেডার: X-API-Key: <আপনার key>

GET  /api/v1/balance
GET  /api/v1/packages
POST /api/v1/buy     {"package":"uc80","qty":1,"client_ref":"আপনার-অর্ডার-আইডি"}
POST /api/v1/topup   {"package":"lite","uid":"1234567890","qty":1,"client_ref":"..."}
GET  /api/v1/orders/{id}

client_ref দিলে একই অনুরোধ দ্বিতীয়বার এলে নতুন অর্ডার হয় না, আগেরটাই ফেরত আসে (ডবল চার্জ থেকে বাঁচায়)।
"""
import json
import time

from starlette.responses import JSONResponse
from starlette.routing import Route

import fulfil
import services as s

_hits: dict[str, list[float]] = {}
LIMIT, WINDOW = 30, 10.0  # ১০ সেকেন্ডে সর্বোচ্চ ৩০ রিকোয়েস্ট


def _err(msg: str, code: int = 400):
    return JSONResponse({"ok": False, "error": msg}, status_code=code)


def _auth(request):
    key = request.headers.get("x-api-key", "")
    u = s.get_user_by_key(key)
    if u is None:
        return None, _err("invalid api key", 401)
    if u["banned"]:
        return None, _err("account disabled", 403)
    t = time.monotonic()
    hits = [x for x in _hits.get(key, []) if t - x < WINDOW]
    if len(hits) >= LIMIT:
        return None, _err("too many requests", 429)
    hits.append(t)
    _hits[key] = hits
    return u, None


def _order_json(o: dict) -> dict:
    codes = o.get("codes")
    if isinstance(codes, str):
        codes = json.loads(codes or "[]")
    return {
        "order_id": o["id"], "status": o["status"], "kind": o["kind"], "qty": o["qty"],
        "done_qty": o["done_qty"], "uid": o["target_uid"] or None,
        "amount": s.fmt(o["amount"]), "refunded": s.fmt(o["refunded"]),
        "codes": codes if o["kind"] == "voucher" else None,
        "client_ref": o.get("client_ref"), "duplicate": bool(o.get("duplicate", False)),
    }


async def _body(request):
    try:
        d = await request.json()
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


async def balance(request):
    u, e = _auth(request)
    if e:
        return e
    return JSONResponse({"ok": True, "balance": s.fmt(u["balance"]), "role": u["role"]})


async def packages(request):
    u, e = _auth(request)
    if e:
        return e
    out = []
    for p in s.list_packages(active_only=True):
        price = s.unit_price(p, u)
        if price <= 0:
            continue
        item = {"code": p["code"], "title": p["title"], "type": p["kind"], "price": s.fmt(price)}
        if p["kind"] == "voucher":
            item["stock"] = s.available_count(p["id"])
        out.append(item)
    return JSONResponse({"ok": True, "packages": out})


def _ref(d: dict):
    r = d.get("client_ref")
    return str(r)[:64] if r not in (None, "") else None


async def buy(request):
    u, e = _auth(request)
    if e:
        return e
    d = await _body(request)
    try:
        o = s.buy_voucher(u["id"], str(d.get("package", "")), d.get("qty", 1), "api", _ref(d))
    except s.BotError as ex:
        return _err(str(ex))
    r = _order_json(o)
    r.update(ok=True, balance=s.fmt(o["balance"]))
    return JSONResponse(r)


async def topup(request):
    u, e = _auth(request)
    if e:
        return e
    d = await _body(request)
    from suppliers import get_supplier
    try:
        o = s.create_shell_order(u["id"], str(d.get("package", "")), str(d.get("uid", "")),
                                 d.get("qty", 1), "api", _ref(d),
                                 "processing" if get_supplier().auto else "pending")
        if not o.get("duplicate"):
            o = await fulfil.run_shell_order(o["id"])
    except s.BotError as ex:
        return _err(str(ex))
    r = _order_json(o)
    r.update(ok=True, balance=s.fmt(o["balance"]))
    return JSONResponse(r)


async def order(request):
    u, e = _auth(request)
    if e:
        return e
    o = s.get_order(int(request.path_params["oid"]))
    if not o or o["user_id"] != u["id"]:
        return _err("order not found", 404)
    r = _order_json(o)
    r["ok"] = True
    return JSONResponse(r)


routes = [
    Route("/api/v1/balance", balance),
    Route("/api/v1/packages", packages),
    Route("/api/v1/buy", buy, methods=["POST"]),
    Route("/api/v1/topup", topup, methods=["POST"]),
    Route("/api/v1/orders/{oid:int}", order),
]
