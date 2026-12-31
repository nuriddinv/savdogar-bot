"""Продажа, возврат, долги."""
from __future__ import annotations

from fractions import Fraction

from . import money, stock
from .core import REFUSALS_LIMIT, Shop
from .errors import DomainError

METHODS = ("cash_uzs", "cash_usd", "card", "debt")


def _customer(shop: Shop, con, customer_id: int | None, new: dict | None) -> int:
    if customer_id is not None:
        if not con.execute("SELECT 1 FROM customers WHERE id=?", (customer_id,)).fetchone():
            raise DomainError("not_found")
        return customer_id
    name = " ".join((new or {}).get("name", "").split())
    if not 1 <= len(name) <= 80:
        raise DomainError("customer_required")
    return con.execute(
        "INSERT INTO customers(name, phone, created_at) VALUES(?,?,?)",
        (name, (new.get("phone") or "").strip()[:32], shop.now()),
    ).lastrowid


def sell(shop: Shop, con, user: dict, req: dict) -> dict:
    cfg = shop.require_mode(con)
    mode, method = cfg["mode"], req["method"]
    if method not in METHODS or (mode == "uzs" and method == "cash_usd"):
        raise DomainError("bad_method")
    rate = shop.current_rate(con, req["rate"]) if mode == "usd" else None
    seller = user["role"] != "owner"
    blocked = seller and shop.refusals(con, user["id"]) >= REFUSALS_LIMIT

    prepared, seen = [], set()
    for ln in req["lines"]:
        p = stock.get_product(con, ln["product_id"])
        if p["id"] in seen:
            raise DomainError("bad_request", 400)
        seen.add(p["id"])
        stock.check_qty(p["unit"], ln["qty"])
        price_uzs = ln["price_uzs"]
        if price_uzs is None:
            price = p["price"]
        else:
            if not 1 <= price_uzs <= money.MAX_PRICE:
                raise DomainError("bad_price", product_id=p["id"])
            if seller and p["price"] > 0:
                if blocked and price_uzs < money.min_discounted_uzs(mode, p["price"], rate, 0):
                    raise DomainError("discount_blocked", product_id=p["id"])
                if price_uzs < money.min_discounted_uzs(mode, p["price"], rate, cfg["seller_discount"]):
                    raise DomainError("discount_limit", product_id=p["id"])
            price = money.unit_price_from_uzs(mode, price_uzs, rate)
        if price_uzs is None and price <= 0:
            raise DomainError("no_price", product_id=p["id"])
        weight = money.line_weight(mode, price, price_uzs, ln["qty"], rate)
        prepared.append((p, ln["qty"], price, price_uzs, weight))

    weight = sum(x[4] for x in prepared)
    if weight > money.MAX_TOTAL_UZS * money.UNITS:
        raise DomainError("too_big")
    t_uzs = money.total_uzs(weight, cfg["round_step"])
    t_usd = money.total_usd(weight, rate) if mode == "usd" else 0
    paid = money.paid_amount(method, mode, t_uzs, t_usd)
    if paid != req["expected_total"]:
        raise DomainError("total_changed", total=paid)
    if paid <= 0:
        raise DomainError("bad_price")

    customer_id = None
    if method == "debt":
        customer_id = _customer(shop, con, req["customer_id"], req["customer"])
        con.execute("UPDATE customers SET balance=balance+? WHERE id=?", (paid, customer_id))

    sale_id = con.execute(
        "INSERT INTO sales(day, created_at, user_id, seller, method, mode, rate, total_uzs, total_usd, paid, "
        "weight, cost_milli, customer_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?)",
        (shop.today(), shop.now(), user["id"], user["name"], method, mode, rate, t_uzs, t_usd, paid, weight,
         customer_id),
    ).lastrowid

    # сначала остатки всех строк, потом себестоимость: иначе по тому, какая ошибка пришла первой, её можно подобрать
    consumed = []
    for p, qty, *_ in prepared:
        taken, missing = stock.consume(con, p["id"], qty)
        if missing:
            if not cfg["allow_negative"]:
                raise DomainError("no_stock", product_id=p["id"], stock=stock.stock_of(con, p["id"]) + qty - missing)
            taken.append((None, missing, p["cost"]))
        consumed.append(taken)

    total_cost = 0
    for (p, qty, price, price_uzs, line_weight), taken in zip(prepared, consumed):
        item_id = con.execute(
            "INSERT INTO sale_items(sale_id, product_id, name, unit, qty, price, price_uzs, weight, cost_milli, "
            "list_price) VALUES(?,?,?,?,?,?,?,?,0,?)",
            (sale_id, p["id"], p["name"], p["unit"], qty, price, price_uzs, line_weight, p["price"]),
        ).lastrowid
        cost = sum(q * c for _, q, c in taken)
        # цена товара не покрывает себестоимость (или не задана): лимит скидки не мешает подбирать её своей ценой
        if blocked and price_uzs is not None and not money.covers_cost(
                mode, money.line_weight(mode, p["price"], None, qty, rate), cost, rate):
            raise DomainError("discount_blocked", product_id=p["id"])
        if not money.covers_cost(mode, line_weight, cost, rate):
            raise DomainError("below_cost", product_id=p["id"])
        con.executemany(
            "INSERT INTO allocations(sale_item_id, product_id, batch_id, qty, unit_cost) VALUES(?,?,?,?,?)",
            [(item_id, p["id"], b, q, c) for b, q, c in taken],
        )
        con.execute("UPDATE sale_items SET cost_milli=? WHERE id=?", (cost, item_id))
        total_cost += cost
    con.execute("UPDATE sales SET cost_milli=? WHERE id=?", (total_cost, sale_id))
    return sale_view(shop, con, sale_id, owner=False, viewer=user)


# ---- чеки
def _returned(con, sale_id: int) -> dict[int, int]:
    return {
        r[0]: r[1]
        for r in con.execute(
            "SELECT ri.sale_item_id, SUM(ri.qty) FROM return_items ri JOIN returns r ON r.id=ri.return_id "
            "WHERE r.sale_id=? GROUP BY ri.sale_item_id",
            (sale_id,),
        )
    }


def can_return(shop: Shop, sale, user: dict) -> bool:
    """Продавец возвращает только свои сегодняшние чеки, владелец — любые."""
    return user["role"] == "owner" or (sale["user_id"] == user["id"] and sale["day"] == shop.today())


def item_discount(sale, item) -> int:
    """Скидка строки в сумах; у чеков до появления list_price неизвестна и считается нулевой."""
    if not item["list_price"]:
        return 0
    return money.discount_uzs(sale["mode"], item["list_price"], sale["rate"], item["qty"], item["weight"])


def sale_view(shop: Shop, con, sale_id: int, owner: bool, viewer: dict | None = None) -> dict:
    s = con.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
    if not s:
        raise DomainError("not_found")
    back = _returned(con, sale_id)
    items = []
    for i in con.execute("SELECT * FROM sale_items WHERE sale_id=? ORDER BY id", (sale_id,)):
        item = {k: i[k] for k in ("id", "product_id", "name", "unit", "qty", "price", "price_uzs")}
        item["returned"] = back.get(i["id"], 0)
        item["sum_uzs"] = money.div_half_up(i["weight"], money.UNITS)
        item["discount_uzs"] = item_discount(s, i)
        if owner:
            item["cost_milli"] = i["cost_milli"]
        items.append(item)
    out = {k: s[k] for k in ("seller", "method", "mode", "rate", "total_uzs", "total_usd", "paid", "customer_id")}
    out.update(sale_id=s["id"], created_at=shop.local(s["created_at"]), items=items)
    out["can_return"] = bool(viewer) and can_return(shop, s, viewer)
    out["returns"] = [
        {"at": shop.local(r["created_at"]), "who": r["who"], "refund": r["refund"]}
        for r in con.execute(
            "SELECT r.created_at, r.refund, COALESCE(u.name, r.user_id) AS who FROM returns r "
            "LEFT JOIN users u ON u.id=r.user_id WHERE r.sale_id=? ORDER BY r.id", (sale_id,))
    ]
    if owner:
        out["cost_milli"] = s["cost_milli"]
    return out


def list_sales(shop: Shop, day: str) -> list[dict]:
    with shop.session() as con:
        return [
            {
                "sale_id": r["id"], "created_at": shop.local(r["created_at"]), "seller": r["seller"],
                "method": r["method"], "total_uzs": r["total_uzs"], "total_usd": r["total_usd"],
                "paid": r["paid"], "has_return": bool(r["has_return"]),
            }
            for r in con.execute(
                "SELECT s.*, EXISTS(SELECT 1 FROM returns r WHERE r.sale_id=s.id) AS has_return "
                "FROM sales s WHERE day=? ORDER BY id DESC LIMIT 300",
                (day,),
            )
        ]


def refund(shop: Shop, con, user: dict, sale_id: int, lines: list[dict]) -> dict:
    """Возврат по курсу и ценам чека. Сумма всех частичных возвратов в точности равна оплате."""
    s = con.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
    if not s:
        raise DomainError("not_found")
    if not can_return(shop, s, user):
        raise DomainError("return_owner_only")  # 422: операции точно нет, мини-апп может её забыть
    items = {r["id"]: r for r in con.execute("SELECT * FROM sale_items WHERE sale_id=?", (sale_id,))}
    before = _returned(con, sale_id)
    after = dict(before)
    asked = {}
    for ln in lines:
        item = items.get(ln["item_id"])
        if not item or ln["item_id"] in asked:
            raise DomainError("bad_request", 400)
        asked[item["id"]] = ln["qty"]
        stock.check_qty(item["unit"], ln["qty"])
        after[item["id"]] = before.get(item["id"], 0) + ln["qty"]
        if after[item["id"]] > item["qty"]:
            raise DomainError("too_many_returned")

    def share(returned: dict) -> Fraction:
        weight = sum((Fraction(items[i]["weight"] * q, items[i]["qty"]) for i, q in returned.items()), Fraction(0))
        return weight / s["weight"]

    old, new = share(before), share(after)

    def part(total: int) -> int:
        return int(total * new) - int(total * old)  # обе величины неотрицательны: int() = floor

    amount, amount_uzs, amount_usd = part(s["paid"]), part(s["total_uzs"]), part(s["total_usd"])

    debt_reduced, cash_out_uzs = 0, 0
    if s["method"] == "debt":
        balance = con.execute("SELECT balance FROM customers WHERE id=?", (s["customer_id"],)).fetchone()[0]
        debt_reduced = min(amount, balance)
        con.execute("UPDATE customers SET balance=balance-? WHERE id=?", (debt_reduced, s["customer_id"]))
        over = amount - debt_reduced
        cash_out_uzs = over * s["rate"] // 100 if s["mode"] == "usd" else over
    elif s["method"] == "cash_uzs":
        cash_out_uzs = amount

    return_id = con.execute(
        "INSERT INTO returns(sale_id, day, created_at, user_id, refund, refund_uzs, refund_usd, debt_reduced, "
        "cash_out_uzs, cost_milli) VALUES(?,?,?,?,?,?,?,?,?,0)",
        (sale_id, shop.today(), shop.now(), user["id"], amount, amount_uzs, amount_usd, debt_reduced, cash_out_uzs),
    ).lastrowid

    cost = 0
    for item_id, qty in asked.items():
        con.execute("INSERT INTO return_items(return_id, sale_item_id, qty) VALUES(?,?,?)", (return_id, item_id, qty))
        need, restocked = qty, []
        for a in con.execute(
            "SELECT * FROM allocations WHERE sale_item_id=? AND qty>returned ORDER BY batch_id IS NULL DESC, id DESC",
            (item_id,),
        ).fetchall():
            if not need:
                break
            take = min(need, a["qty"] - a["returned"])
            con.execute("UPDATE allocations SET returned=returned+? WHERE id=?", (take, a["id"]))
            if a["batch_id"] is not None:
                con.execute("UPDATE batches SET qty_left=qty_left+? WHERE id=?", (take, a["batch_id"]))
                restocked.append(a["batch_id"])
            cost += take * a["unit_cost"]
            need -= take
        for batch_id in restocked:
            stock.cover_shortage(con, batch_id)
    con.execute("UPDATE returns SET cost_milli=? WHERE id=?", (cost, return_id))
    return {
        "return_id": return_id, "sale_id": sale_id, "method": s["method"], "mode": s["mode"], "refund": amount,
        "debt_reduced": debt_reduced, "cash_out_uzs": cash_out_uzs,
    }


# ---- долги
def debts(shop: Shop) -> list[dict]:
    with shop.session() as con:
        return [
            {"id": r["id"], "name": r["name"], "phone": r["phone"], "balance": r["balance"]}
            for r in con.execute("SELECT * FROM customers ORDER BY balance=0, name LIMIT 500")
        ]


def debt_card(shop: Shop, customer_id: int) -> dict:
    with shop.session() as con:
        c = con.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
        if not c:
            raise DomainError("not_found")
        cfg = shop.require_mode(con)
        history = [
            {"kind": r["kind"], "at": shop.local(r["at"]), "amount": r["amount"], "who": r["who"] or ""}
            for r in con.execute(
                "SELECT 'sale' AS kind, created_at AS at, paid AS amount, seller AS who FROM sales "
                "WHERE customer_id=:c AND method='debt' "
                "UNION ALL SELECT 'payment', p.created_at, -p.applied, u.name FROM payments p "
                "LEFT JOIN users u ON u.id=p.user_id WHERE p.customer_id=:c "
                "UNION ALL SELECT 'return', r.created_at, -r.debt_reduced, u.name FROM returns r JOIN sales s "
                "ON s.id=r.sale_id LEFT JOIN users u ON u.id=r.user_id WHERE s.customer_id=:c AND r.debt_reduced>0 ORDER BY at DESC LIMIT 100",
                {"c": customer_id},
            )
        ]
        full_uzs = c["balance"]
        rate = None
        if cfg["mode"] == "usd":
            rate = shop.rate_state(con)["today"]
            full_uzs = money.ceil_to(c["balance"] * rate, 100, cfg["round_step"]) if rate else None
        return {
            "id": c["id"], "name": c["name"], "phone": c["phone"], "balance": c["balance"],
            "full_uzs": full_uzs, "rate": rate, "history": history,
        }


def pay_debt(shop: Shop, con, user: dict, req: dict) -> dict:
    cfg = shop.require_mode(con)
    mode, currency, amount = cfg["mode"], req["currency"], req["amount"]
    if currency not in ("uzs", "usd") or (mode == "uzs" and currency == "usd"):
        raise DomainError("bad_method")
    rate = shop.current_rate(con, req["rate"]) if mode == "usd" else None
    c = con.execute("SELECT * FROM customers WHERE id=?", (req["customer_id"],)).fetchone()
    if not c:
        raise DomainError("not_found")
    balance = c["balance"]
    if not 1 <= amount <= money.MAX_TOTAL_UZS:
        raise DomainError("bad_price")
    if balance <= 0:
        raise DomainError("over_debt", max=0)

    if mode == "uzs" or currency == "usd":
        if amount > balance:
            raise DomainError("over_debt", max=balance)
        applied = amount
    else:
        # долг в центах, платят сумами: сумма «весь долг» округлена вверх до шага и закрывает ровно в ноль
        full = money.ceil_to(balance * rate, 100, cfg["round_step"])
        if amount > full:
            raise DomainError("over_debt", max=full)
        applied = balance if amount * 100 >= balance * rate else amount * 100 // rate
        if applied <= 0:
            raise DomainError("too_small")

    con.execute("UPDATE customers SET balance=balance-? WHERE id=?", (applied, c["id"]))
    con.execute(
        "INSERT INTO payments(customer_id, day, created_at, user_id, currency, amount, rate, applied) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (c["id"], shop.today(), shop.now(), user["id"], currency, amount, rate, applied),
    )
    return {"customer_id": c["id"], "applied": applied, "balance": balance - applied}
