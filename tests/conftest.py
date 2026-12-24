import itertools
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import sales, stock
from app.core import Shop

OWNER, SELLER = 1001, 2002
TZ = ZoneInfo("Asia/Tashkent")


class Clock:
    def __init__(self):
        self.t = datetime(2026, 3, 10, 12, 0, tzinfo=TZ).timestamp()

    def __call__(self):
        return self.t

    def days(self, n):
        self.t += n * 86400


class World:
    """Магазин с владельцем и продавцом; короткие вызовы операций."""

    def __init__(self, path, mode="usd", rate=12800):
        self.clock = Clock()
        self.shop = Shop(path, clock=self.clock)
        self.seq = itertools.count(1)
        assert self.shop.start(OWNER, "Ega") == "owner"
        assert self.shop.start(SELLER, "Sotuvchi", self.shop.invite(OWNER)) == "seller"
        self.owner, self.seller = self.shop.user(OWNER), self.shop.user(SELLER)
        self.shop.set_mode(mode)
        self.mode = mode
        if mode == "usd" and rate:
            self.shop.set_rate(self.owner, rate)

    def op(self, user, kind, body, action, op_id=None):
        return self.shop.operation(user["id"], kind, op_id or f"op-{next(self.seq):08d}", body, action)

    def product(self, name="Choy", price=200, cost=100, qty=10_000, unit="pcs", barcode="", **kw):
        data = {"id": None, "name": name, "barcode": barcode, "unit": unit, "price": price, "cost": cost,
                "min_qty": 0, "initial_qty": qty, "active": True, **kw}
        return self.op(self.owner, "product", data,
                       lambda c: stock.save_product(self.shop, c, OWNER, data))["id"]

    def receipt(self, pid, qty, cost, price=None):
        lines = [{"product_id": pid, "qty": qty, "cost": cost, "price": price}]
        return self.op(self.owner, "receipt", {"lines": lines},
                       lambda c: stock.receipt(self.shop, c, OWNER, lines))

    def stock(self, pid):
        with self.shop.session() as con:
            return stock.stock_of(con, pid)

    def cfg(self):
        with self.shop.session() as con:
            return self.shop.config(con), self.shop.rate_state(con)

    def body(self, lines, method="cash_uzs", customer=None, customer_id=None, expected=None):
        """Тело продажи так, как его собирает мини-апп."""
        from app import money

        cfg, rates = self.cfg()
        rate = rates["today"] if self.mode == "usd" else None
        full = [{"product_id": l[0], "qty": l[1], "price_uzs": l[2] if len(l) > 2 else None} for l in lines]
        if expected is None:
            weight = 0
            with self.shop.session() as con:
                for ln in full:
                    price = con.execute("SELECT price FROM products WHERE id=?", (ln["product_id"],)).fetchone()[0]
                    weight += money.line_weight(self.mode, price, ln["price_uzs"], ln["qty"], rate)
            expected = money.paid_amount(
                method, self.mode, money.total_uzs(weight, cfg["round_step"]),
                money.total_usd(weight, rate) if rate else 0)
        return {"method": method, "rate": rate, "expected_total": expected, "lines": full,
                "customer_id": customer_id, "customer": customer}

    def sell(self, lines, method="cash_uzs", user=None, op_id=None, **kw):
        user = user or self.owner
        body = self.body(lines, method, **kw)
        return self.op(user, "sale", body, lambda c: sales.sell(self.shop, c, user, body), op_id)

    def refund(self, sale, qtys):
        lines = [{"item_id": sale["items"][i]["id"], "qty": q} for i, q in qtys.items()]
        return self.op(self.owner, "return", {"sale_id": sale["sale_id"], "lines": lines},
                       lambda c: sales.refund(self.shop, c, self.owner, sale["sale_id"], lines))

    def pay(self, customer_id, amount, currency="uzs"):
        _, rates = self.cfg()
        req = {"customer_id": customer_id, "currency": currency, "amount": amount,
               "rate": rates["today"] if self.mode == "usd" else None}
        return self.op(self.owner, "payment", req, lambda c: sales.pay_debt(self.shop, c, self.owner, req))

    def scalar(self, sql, *args):
        with self.shop.session() as con:
            return con.execute(sql, args).fetchone()[0]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path / "shop.db")


@pytest.fixture
def uzs(tmp_path):
    return World(tmp_path / "shop.db", mode="uzs")
