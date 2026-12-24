"""HTTP API мини-аппа и раздача статики."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import tempfile
from collections import defaultdict, deque
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from . import excel, initdata, money, reports, sales, stock
from . import validate as v
from .config import Settings, t
from .core import REFUSALS_LIMIT, Shop
from .errors import DomainError
from .notify import Notifier, fmt_sum, fmt_usd

log = logging.getLogger("savdogar")

WEBAPP = Path(__file__).resolve().parent.parent / "webapp"
MAX_BODY = 64 * 1024
PAGE = 200             # товаров в одном ответе
RATE_LIMIT = 120       # запросов в минуту на пользователя
CLOSE_PAUSE = 600      # продавец не закрывает один день чаще раза в 10 минут
PROBE_ALERTS = (3, REFUSALS_LIMIT)  # на каком по счёту отказе «ниже себестоимости» написать владельцу
PROXY_HEADERS = ("Forwarded", "Via", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; media-src 'self' blob: mediastream:; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"
)

SHOP = web.AppKey("shop", Shop)
SETTINGS = web.AppKey("settings", Settings)
NOTIFIER = web.AppKey("notifier", Notifier)
STATE = web.AppKey("state", dict)

ROUTES: list[tuple] = []


def route(path: str, spec: dict | None = None, owner: bool = False):
    def register(fn):
        ROUTES.append((path, v.obj(spec or {}), owner, fn))
        return fn
    return register


def error(status: int, code: str, **extra) -> web.Response:
    return web.json_response({"error": {"code": code, **extra}}, status=status)


def _authenticate(request: web.Request) -> dict:
    settings, shop = request.app[SETTINGS], request.app[SHOP]
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if settings.dev and scheme == "dev":
        name, _, key = value.partition(".")
        # ключ виден только в консоли: даже прокси на этой же машине не откроет вход посторонним
        if not settings.dev_key or not hmac.compare_digest(key.encode("utf-8", "replace"), settings.dev_key.encode()):
            raise DomainError("unauthorized", 401)
        if not re.fullmatch(r"[0-9]{1,15}", name):
            raise DomainError("unauthorized", 401)
        # Host проверяется против DNS rebinding
        host = urlsplit("//" + request.host).hostname
        proxied = any(name in request.headers for name in PROXY_HEADERS)
        if proxied or request.remote not in LOCAL_HOSTS or host not in LOCAL_HOSTS:
            raise DomainError("unauthorized", 401)
        uid = int(name)
        if not shop.user(uid) and not shop.owner():
            shop.start(uid, "Dev")
    elif scheme == "tma" and value and settings.token:
        try:
            uid = initdata.verify(value, settings.token, shop.clock())["id"]
        except ValueError as exc:
            raise DomainError(str(exc), 401) from None
    else:
        raise DomainError("unauthorized", 401)
    user = shop.user(uid)  # роль и отключение — всегда из базы
    if not user:
        raise DomainError("forbidden", 403)
    hits = request.app[STATE]["hits"][uid]
    now = shop.clock()
    while hits and now - hits[0] > 60:
        hits.popleft()
    if len(hits) >= RATE_LIMIT:
        raise DomainError("too_many_requests", 429)
    hits.append(now)
    return user


def _handler(rule, owner_only, fn):
    async def handle(request: web.Request) -> web.Response:
        user = None
        try:
            user = _authenticate(request)
            if owner_only and user["role"] != "owner":
                raise DomainError("forbidden", 403)
            if request.content_type != "application/json":
                raise DomainError("bad_request", 400)
            raw = await request.content.read(MAX_BODY + 1)
            while len(raw) <= MAX_BODY and not request.content.at_eof():
                raw += await request.content.read(MAX_BODY + 1 - len(raw))
            if len(raw) > MAX_BODY:
                raise DomainError("too_large", 413)
            try:
                body = json.loads(raw or b"{}")
            except (ValueError, RecursionError):
                raise DomainError("bad_request", 400) from None
            result = await fn(request.app, user, rule(body))
            return web.json_response(result)
        except DomainError as exc:
            log.info("uid=%s %s %s", user["id"] if user else "?", request.path, exc.code)
            extra = dict(exc.extra)
            return error(exc.status, exc.code, **extra)
        except Exception:
            log.exception("uid=%s %s", user["id"] if user else "?", request.path)
            return error(500, "internal")
    return handle


def _operation(app, user, kind: str, body: dict, action):
    payload = {k: val for k, val in body.items() if k != "op_id"}
    return app[SHOP].operation(user["id"], kind, body["op_id"], payload, action)


def _later(app, coro) -> None:
    """Сообщения владельцу уходят в фоне: касса не ждёт Telegram."""
    task = asyncio.create_task(coro)
    app[STATE]["tasks"].add(task)
    task.add_done_callback(app[STATE]["tasks"].discard)


# ---- общее
async def _close_missed_once(app) -> None:
    """Раз в день при первом обращении: если сервис не засыпал, «следующий запуск» мог не случиться."""
    shop = app[SHOP]
    if app[STATE]["missed"] != shop.today():
        app[STATE]["missed"] = shop.today()
        shop.cleanup()
        if reports.close_missed(shop):
            _later(app, app[NOTIFIER].flush_closes())


@route("me")
async def me(app, user, body):
    shop = app[SHOP]
    await _close_missed_once(app)
    with shop.session() as con:
        cfg, rate = shop.config(con), shop.rate_state(con)
    return {
        "id": user["id"], "role": user["role"], "name": user["name"], "lang": user["lang"],
        "today": shop.today(), "rate": rate, **cfg,
    }


@route("lang", {"lang": v.string(10)})
async def lang(app, user, body):
    app[SHOP].set_lang(user["id"], body["lang"])
    return {"ok": True}


@route("setup", {"mode": v.string(3)}, owner=True)
async def setup(app, user, body):
    app[SHOP].set_mode(body["mode"])
    return {"ok": True}


@route("settings/save", {"round_step": v.integer(1, 10000), "allow_negative": v.boolean,
                         "seller_discount": v.integer(0, 100)}, owner=True)
async def settings_save(app, user, body):
    app[SHOP].save_settings(body["round_step"], body["allow_negative"], body["seller_discount"])
    return {"ok": True}


@route("rate/set", {"rate": v.integer(1, money.MAX_RATE)}, owner=True)
async def rate_set(app, user, body):
    return {"rate": app[SHOP].set_rate(user, body["rate"])}


@route("rate/confirm")
async def rate_confirm(app, user, body):
    rate, fresh = app[SHOP].confirm_rate(user)
    if fresh and user["role"] == "seller":
        await app[NOTIFIER].owner("seller_rate", name=user["name"], rate=rate)
    return {"rate": rate}


@route("rate/ask")
async def rate_ask(app, user, body):
    """Продавец без прошлого курса просит владельца ввести его (не чаще раза в день)."""
    key = (app[SHOP].today(), user["id"])
    if user["role"] == "seller" and key not in app[STATE]["asked"]:
        app[STATE]["asked"].add(key)
        await app[NOTIFIER].owner("seller_waits_rate", name=user["name"])
    return {"ok": True}


# ---- товары и склад
@route("products/list", {"q": v.optional(v.string(100)), "low": v.optional(v.boolean),
                         "ids": v.optional(v.id_list)})
async def products_list(app, user, body):
    found = stock.list_products(app[SHOP], user["role"] == "owner", body["q"] or "", low=bool(body["low"]),
                                ids=body["ids"], limit=PAGE + 1)
    return {"items": found[:PAGE], "more": len(found) > PAGE}


@route("products/by_code", {"code": v.string(32)})
async def products_by_code(app, user, body):
    return {"items": stock.list_products(app[SHOP], user["role"] == "owner", barcode=body["code"].strip())}


PRODUCT = {
    "op_id": v.op_id, "id": v.optional(v.integer(1)), "name": v.string(200), "barcode": v.string(32),
    "unit": v.string(3), "price": v.integer(0, money.MAX_PRICE), "cost": v.integer(0, money.MAX_PRICE),
    "min_qty": v.integer(0, money.MAX_QTY), "initial_qty": v.integer(0, money.MAX_QTY), "active": v.boolean,
}


@route("products/save", PRODUCT, owner=True)
async def products_save(app, user, body):
    return _operation(app, user, "product", body,
                      lambda con: stock.save_product(app[SHOP], con, user["id"], body))


@route("receipt", {"op_id": v.op_id, "lines": v.items({
    "product_id": v.integer(1), "qty": v.integer(1, money.MAX_QTY), "cost": v.integer(0, money.MAX_PRICE),
    "price": v.optional(v.integer(0, money.MAX_PRICE))})}, owner=True)
async def receipt(app, user, body):
    return _operation(app, user, "receipt", body,
                      lambda con: stock.receipt(app[SHOP], con, user["id"], body["lines"]))


@route("writeoff", {"op_id": v.op_id, "note": v.string(200), "lines": v.items({
    "product_id": v.integer(1), "qty": v.integer(1, money.MAX_QTY)})}, owner=True)
async def writeoff(app, user, body):
    return _operation(app, user, "writeoff", body,
                      lambda con: stock.writeoff(app[SHOP], con, user["id"], body["lines"], body["note"]))


@route("inventory", {"op_id": v.op_id, "lines": v.items({
    "product_id": v.integer(1), "counted": v.integer(0, money.MAX_QTY)})}, owner=True)
async def inventory(app, user, body):
    return _operation(app, user, "inventory", body,
                      lambda con: stock.inventory(app[SHOP], con, user["id"], body["lines"]))


# ---- продажи
SALE = {
    "op_id": v.op_id, "method": v.string(10), "rate": v.optional(v.integer(1, money.MAX_RATE)),
    "expected_total": v.integer(0),
    "lines": v.items({"product_id": v.integer(1), "qty": v.integer(1, money.MAX_QTY),
                      "price_uzs": v.optional(v.integer(1, money.MAX_PRICE))}, limit=100),
    "customer_id": v.optional(v.integer(1)),
    "customer": v.optional(v.obj({"name": v.string(80), "phone": v.optional(v.string(32))})),
}


@route("sale", SALE)
async def sale(app, user, body):
    try:
        return _operation(app, user, "sale", body, lambda con: sales.sell(app[SHOP], con, user, body))
    except DomainError as exc:
        if exc.code == "below_cost" and user["role"] == "seller" and any(
                ln["price_uzs"] is not None for ln in body["lines"]):
            count = app[SHOP].note_refusal(user["id"], exc.extra["product_id"])
            if count in PROBE_ALERTS:
                _later(app, app[NOTIFIER].owner("seller_probe", name=user["name"], n=count))
        raise


@route("sales/list", {"day": v.optional(v.string(10))})
async def sales_list(app, user, body):
    day = body["day"] or app[SHOP].today()
    try:
        date.fromisoformat(day)
    except ValueError:
        v.fail()
    return {"day": day, "items": sales.list_sales(app[SHOP], day)}


@route("sales/get", {"sale_id": v.integer(1)})
async def sales_get(app, user, body):
    with app[SHOP].session() as con:
        return sales.sale_view(app[SHOP], con, body["sale_id"], user["role"] == "owner", viewer=user)


@route("return", {"op_id": v.op_id, "sale_id": v.integer(1), "lines": v.items({
    "item_id": v.integer(1), "qty": v.integer(1, money.MAX_QTY)}, limit=100)})
async def sale_return(app, user, body):
    result = _operation(app, user, "return", body,
                        lambda con: sales.refund(app[SHOP], con, user, body["sale_id"], body["lines"]))
    if user["role"] == "seller" and not result.get("duplicate"):
        in_usd = money.is_usd(result["method"], result["mode"])
        amount = fmt_usd(result["refund"]) if in_usd else fmt_sum(result["refund"])
        _later(app, app[NOTIFIER].owner("seller_return", name=user["name"], sale=result["sale_id"], v=amount))
    return result


# ---- долги
@route("debts/list")
async def debts_list(app, user, body):
    return {"items": sales.debts(app[SHOP])}


@route("debts/get", {"customer_id": v.integer(1)})
async def debts_get(app, user, body):
    return sales.debt_card(app[SHOP], body["customer_id"])


@route("debts/pay", {"op_id": v.op_id, "customer_id": v.integer(1), "currency": v.string(3),
                     "amount": v.integer(1), "rate": v.optional(v.integer(1, money.MAX_RATE))})
async def debts_pay(app, user, body):
    return _operation(app, user, "payment", body, lambda con: sales.pay_debt(app[SHOP], con, user, body))


# ---- отчёты и день
@route("reports", {"period": v.string(5)}, owner=True)
async def report(app, user, body):
    if body["period"] not in reports.PERIODS:
        v.fail()
    return reports.period(app[SHOP], body["period"])


@route("day/close", {"op_id": v.op_id})
async def day_close(app, user, body):
    shop = app[SHOP]
    result = _operation(app, user, "close", body,
                        lambda con: reports.close_day(shop, con, user["id"], shop.today(),
                                                      CLOSE_PAUSE if user["role"] == "seller" else 0))
    sent = await app[NOTIFIER].flush_closes()
    return {"day": result["day"], "sent": sent, "duplicate": result.get("duplicate", False)}


# ---- продавцы и файлы
@route("users/list", owner=True)
async def users_list(app, user, body):
    return {"items": app[SHOP].sellers()}


@route("users/invite", owner=True)
async def users_invite(app, user, body):
    token = app[SHOP].invite(user["id"])
    username = app[STATE]["bot_username"]
    return {"link": f"https://t.me/{username}?start=inv_{token}" if username else f"/start inv_{token}"}


@route("users/active", {"user_id": v.integer(1), "active": v.boolean}, owner=True)
async def users_active(app, user, body):
    app[SHOP].set_seller_active(body["user_id"], body["active"])
    return {"ok": True}


@route("export", owner=True)
async def export(app, user, body):
    data = excel.export(app[SHOP], t(user["lang"], "export_headers").split("|"))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "products.xlsx"
        path.write_bytes(data)
        try:
            await app[NOTIFIER].send_file(user["id"], path, f"savdogar-{app[SHOP].today()}.xlsx",
                                          t(user["lang"], "export_caption"))
        except Exception as exc:  # без текста исключения: в нём может быть токен
            log.error("export: %s", type(exc).__name__)
            raise DomainError("send_failed", 502) from None
    return {"ok": True}


# ---- приложение
async def health(request: web.Request) -> web.Response:
    with request.app[SHOP].session() as con:
        con.execute("SELECT 1 FROM meta LIMIT 1")
    return web.json_response({"ok": True})


async def index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEBAPP / "index.html")


@web.middleware
async def headers(request: web.Request, handler):
    response = await handler(request)
    response.headers["Cache-Control"] = "no-store" if request.path.startswith("/api/") else "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = CSP
    return response


def make_app(shop: Shop, settings: Settings, notifier: Notifier) -> web.Application:
    app = web.Application(client_max_size=256 * 1024, middlewares=[headers])
    app[SHOP], app[SETTINGS], app[NOTIFIER] = shop, settings, notifier
    app[STATE] = {"hits": defaultdict(deque), "missed": None, "asked": set(), "tasks": set(), "bot_username": ""}
    app.router.add_get("/health", health)
    app.router.add_get("/", index)
    for folder in ("js", "css", "vendor"):
        app.router.add_static(f"/{folder}/", WEBAPP / folder)
    for path, rule, owner_only, fn in ROUTES:
        app.router.add_post(f"/api/{path}", _handler(rule, owner_only, fn))
    return app
