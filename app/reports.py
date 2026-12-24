"""Отчёты и закрытие дня."""
from __future__ import annotations

import json
from datetime import date, timedelta
from fractions import Fraction

from . import money
from .errors import DomainError
from .core import Shop
from .sales import item_discount
from .stock import STOCK_SQL

PERIODS = {"day": 1, "week": 7, "month": 30}


def build(shop: Shop, con, first: str, last: str) -> dict:
    cfg = shop.config(con)
    rng = (first, last)
    out = {"from": first, "to": last, "mode": cfg["mode"]}
    sales = con.execute("SELECT * FROM sales WHERE day BETWEEN ? AND ?", rng).fetchall()
    returns = con.execute(
        "SELECT r.*, s.method, s.rate FROM returns r JOIN sales s ON s.id=r.sale_id WHERE r.day BETWEEN ? AND ?", rng
    ).fetchall()
    out["sales_count"] = len(sales)
    out["methods"] = {m: sum(s["paid"] for s in sales if s["method"] == m)
                      for m in ("cash_uzs", "cash_usd", "card", "debt")}
    out["returns"] = {
        "count": len(returns),
        "cash_uzs": sum(r["cash_out_uzs"] for r in returns),
        "cash_usd": sum(r["refund"] for r in returns if r["method"] == "cash_usd"),
        "card": sum(r["refund"] for r in returns if r["method"] == "card"),
        "debt": sum(r["debt_reduced"] for r in returns),
    }
    pays = con.execute(
        "SELECT currency, SUM(amount) FROM payments WHERE day BETWEEN ? AND ? GROUP BY currency", rng
    ).fetchall()
    out["payments"] = {"uzs": 0, "usd": 0, **{p[0]: p[1] for p in pays}}

    revenue_uzs = sum(s["total_uzs"] for s in sales) - sum(r["refund_uzs"] for r in returns)
    revenue_usd = sum(s["total_usd"] for s in sales) - sum(r["refund_usd"] for r in returns)
    cost = sum(s["cost_milli"] for s in sales) - sum(r["cost_milli"] for r in returns)
    out["revenue_uzs"], out["revenue_usd"] = revenue_uzs, revenue_usd
    if cfg["mode"] == "usd":
        cost_uzs = sum(s["cost_milli"] * (s["rate"] or 0) for s in sales) - sum(
            r["cost_milli"] * (r["rate"] or 0) for r in returns
        )
        out["profit_usd"] = revenue_usd - money.div_half_up(cost, money.QTY)
        out["profit_uzs"] = revenue_uzs - money.div_half_up(cost_uzs, money.QTY * 100)
    else:
        out["profit_usd"] = 0
        out["profit_uzs"] = revenue_uzs - money.div_half_up(cost, money.QTY)
    out["top"] = _top(con, rng)
    out["discounts_uzs"] = sum(item_discount(r, r) for r in con.execute(
        "SELECT i.list_price, i.qty, i.weight, s.mode, s.rate FROM sale_items i JOIN sales s ON s.id=i.sale_id "
        "WHERE s.day BETWEEN ? AND ?", rng))
    return out


def _top(con, rng) -> list[dict]:
    """Топ товаров по выручке в сумах (за вычетом возвратов этих же дней)."""
    agg: dict[int, dict] = {}

    def add(row, qty: int, sign: int):
        a = agg.setdefault(row["product_id"], {"name": row["name"], "unit": row["unit"], "qty": 0, "uzs": Fraction(0)})
        a["qty"] += sign * qty
        a["uzs"] += sign * Fraction(row["total_uzs"] * row["weight"] * qty, row["sale_weight"] * row["qty"])

    base = "i.product_id, i.name, i.unit, i.qty, i.weight, s.total_uzs, s.weight AS sale_weight"
    for r in con.execute(
        f"SELECT {base} FROM sale_items i JOIN sales s ON s.id=i.sale_id WHERE s.day BETWEEN ? AND ?", rng
    ):
        add(r, r["qty"], 1)
    for r in con.execute(
        f"SELECT {base}, ri.qty AS back FROM return_items ri JOIN returns rt ON rt.id=ri.return_id "
        "JOIN sale_items i ON i.id=ri.sale_item_id JOIN sales s ON s.id=i.sale_id WHERE rt.day BETWEEN ? AND ?",
        rng,
    ):
        add(r, r["back"], -1)
    top = sorted(agg.values(), key=lambda a: (-a["uzs"], a["name"]))[:10]
    return [{"name": a["name"], "unit": a["unit"], "qty": a["qty"], "uzs": int(a["uzs"])} for a in top]


def period(shop: Shop, name: str) -> dict:
    today = shop.today()
    first = (date.fromisoformat(today) - timedelta(days=PERIODS[name] - 1)).isoformat()
    with shop.session() as con:
        return build(shop, con, first, today)


def _marks(con) -> tuple[int, int, int]:
    return tuple(
        con.execute(f"SELECT COALESCE(MAX(id),0) FROM {t}").fetchone()[0] for t in ("sales", "returns", "payments")
    )


def close_day(shop: Shop, con, user_id: int | None, day: str, pause: int = 0) -> dict:
    """pause: сколько секунд должно пройти после прошлого закрытия этого дня."""
    marks = _marks(con)
    last = con.execute("SELECT * FROM closes WHERE day=? ORDER BY id DESC LIMIT 1", (day,)).fetchone()
    if last and (last["last_sale"], last["last_return"], last["last_payment"]) == marks:
        return {"close_id": last["id"], "day": day}  # ничего не изменилось: второй отчёт не нужен
    if last and shop.now() - last["created_at"] < pause:
        raise DomainError("close_too_soon")
    report = build(shop, con, day, day)
    report["low"] = [
        {"name": r["name"], "unit": r["unit"], "stock": r["stock"]}
        for r in con.execute(
            f"SELECT * FROM (SELECT p.name, p.unit, p.min_qty, {STOCK_SQL} AS stock FROM products p "
            "WHERE p.active=1 AND p.min_qty>0) WHERE stock<=min_qty ORDER BY name LIMIT 30"
        )
    ]
    close_id = con.execute(
        "INSERT INTO closes(day, created_at, user_id, report, last_sale, last_return, last_payment) "
        "VALUES(?,?,?,?,?,?,?)",
        (day, shop.now(), user_id, json.dumps(report, ensure_ascii=False), *marks),
    ).lastrowid
    return {"close_id": close_id, "day": day}


def close_missed(shop: Shop) -> int:
    """Закрыть прошедшие дни, в которых после последнего закрытия остались операции."""
    today = shop.today()
    with shop.tx() as con:
        days = [
            r[0]
            for r in con.execute(
                """
                WITH c AS (SELECT day, MAX(last_sale) s, MAX(last_return) r, MAX(last_payment) p
                           FROM closes GROUP BY day)
                SELECT x.day FROM sales x LEFT JOIN c ON c.day=x.day WHERE x.day<:t AND x.id>COALESCE(c.s,0)
                UNION SELECT x.day FROM returns x LEFT JOIN c ON c.day=x.day WHERE x.day<:t AND x.id>COALESCE(c.r,0)
                UNION SELECT x.day FROM payments x LEFT JOIN c ON c.day=x.day WHERE x.day<:t AND x.id>COALESCE(c.p,0)
                ORDER BY 1
                """,
                {"t": today},
            )
        ]
        for day in days:
            close_day(shop, con, None, day)
    return len(days)


def unsent(shop: Shop) -> list[dict]:
    with shop.session() as con:
        return [
            {"close_id": r["id"], "day": r["day"], "report": json.loads(r["report"])}
            for r in con.execute("SELECT * FROM closes WHERE sent_at IS NULL ORDER BY id")
        ]


def mark_sent(shop: Shop, close_id: int) -> None:
    with shop.tx() as con:
        con.execute("UPDATE closes SET sent_at=? WHERE id=?", (shop.now(), close_id))
