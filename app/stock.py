"""Товары, партии FIFO, приход, списание, инвентаризация."""
from __future__ import annotations

from . import money
from .core import Shop
from .errors import DomainError

MAX_COST_MILLI = 10**18  # помещается в int64

STOCK_SQL = (
    # qty_left>0 не меняет сумму, но включает индекс batches_fifo
    "(SELECT COALESCE(SUM(qty_left),0) FROM batches b WHERE b.product_id=p.id AND b.qty_left>0) - "
    "(SELECT COALESCE(SUM(qty-returned),0) FROM allocations a WHERE a.product_id=p.id AND a.batch_id IS NULL)"
)


def norm_barcode(code: str) -> str:
    """UPC-A (12 цифр) и EAN-13 с ведущим нулём — один код: телефоны читают его по-разному."""
    code = code.strip()
    return "0" + code if len(code) == 12 and code.isascii() and code.isdigit() else code


def stock_of(con, product_id: int) -> int:
    return con.execute(f"SELECT {STOCK_SQL} FROM products p WHERE p.id=?", (product_id,)).fetchone()[0]


def public_product(row, owner: bool) -> dict:
    """Себестоимость попадает в ответ только владельцу."""
    out = {k: row[k] for k in ("id", "name", "barcode", "unit", "price", "min_qty", "stock")}
    out["active"] = bool(row["active"])
    if owner:
        out["cost"] = row["cost"]
    return out


def list_products(shop: Shop, owner: bool, query: str = "", barcode: str | None = None, low: bool = False,
                  ids: list[int] | None = None, limit: int = 300) -> list[dict]:
    sql = f"SELECT p.*, {STOCK_SQL} AS stock FROM products p"
    with shop.session() as con:
        if barcode is not None:
            rows = con.execute(sql + " WHERE p.barcode=? AND p.active=1", (norm_barcode(barcode),)).fetchall()
        elif ids is not None:
            rows = con.execute(sql + f" WHERE p.id IN ({','.join('?' * len(ids))})", ids).fetchall()
        else:
            rows = con.execute(sql + " ORDER BY p.name, p.id").fetchall()
    needle = query.casefold().strip()
    out = []
    for r in rows:
        if not r["active"] and not owner:
            continue
        if needle and needle not in r["name"].casefold() and needle not in (r["barcode"] or ""):
            continue
        if low and not (r["active"] and r["min_qty"] > 0 and r["stock"] <= r["min_qty"]):
            continue
        out.append(public_product(r, owner))
        if len(out) >= limit:
            break
    return out


def check_qty(unit: str, qty: int, allow_zero: bool = False) -> None:
    if not (0 if allow_zero else 1) <= qty <= money.MAX_QTY or (unit == "pcs" and qty % money.QTY):
        raise DomainError("bad_qty")


def get_product(con, product_id: int, active: bool = True):
    row = con.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
    if not row or (active and not row["active"]):
        raise DomainError("not_found", product_id=product_id)
    return row


# ---- партии
def cover_shortage(con, batch_id: int) -> None:
    """Новый остаток сначала закрывает недостачу. Себестоимость старых чеков не меняется."""
    batch = con.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    left = batch["qty_left"]
    rows = con.execute(
        "SELECT * FROM allocations WHERE product_id=? AND batch_id IS NULL AND qty>returned ORDER BY id",
        (batch["product_id"],),
    ).fetchall()
    for a in rows:
        if not left:
            break
        take = min(left, a["qty"] - a["returned"])
        con.execute("UPDATE allocations SET qty=qty-? WHERE id=?", (take, a["id"]))
        con.execute(
            "INSERT INTO allocations(sale_item_id, product_id, batch_id, qty, unit_cost) VALUES(?,?,?,?,?)",
            (a["sale_item_id"], a["product_id"], batch_id, take, a["unit_cost"]),
        )
        left -= take
    con.execute("UPDATE batches SET qty_left=? WHERE id=?", (left, batch_id))


def add_batch(shop: Shop, con, product_id: int, qty: int, unit_cost: int) -> None:
    batch_id = con.execute(
        "INSERT INTO batches(product_id, qty, qty_left, unit_cost, created_at) VALUES(?,?,?,?,?)",
        (product_id, qty, qty, unit_cost, shop.now()),
    ).lastrowid
    cover_shortage(con, batch_id)


def consume(con, product_id: int, qty: int) -> tuple[list[tuple[int, int, int]], int]:
    """Списать из старых партий. -> ([(batch_id, qty, unit_cost)], не хватило)."""
    taken, need = [], qty
    for b in con.execute(
        "SELECT id, qty_left, unit_cost FROM batches WHERE product_id=? AND qty_left>0 ORDER BY id", (product_id,)
    ).fetchall():
        if not need:
            break
        take = min(need, b["qty_left"])
        con.execute("UPDATE batches SET qty_left=qty_left-? WHERE id=?", (take, b["id"]))
        taken.append((b["id"], take, b["unit_cost"]))
        need -= take
    return taken, need


# ---- карточка товара
def _clean_product(data: dict) -> dict:
    name = " ".join(data["name"].split())
    barcode = norm_barcode(data["barcode"]) or None
    if not 1 <= len(name) <= 120:
        raise DomainError("bad_name")
    if barcode is not None and not (barcode.isascii() and barcode.isalnum() and len(barcode) <= 32):
        raise DomainError("bad_barcode")
    if data["unit"] not in ("pcs", "kg"):
        raise DomainError("bad_request", 400)
    for key in ("price", "cost"):
        if not 0 <= data[key] <= money.MAX_PRICE:
            raise DomainError("bad_price")
    check_qty(data["unit"], data["min_qty"], allow_zero=True)
    check_qty(data["unit"], data["initial_qty"], allow_zero=True)
    return {**data, "name": name, "barcode": barcode}


def save_product(shop: Shop, con, user_id: int, data: dict) -> dict:
    """Создать (id=None) или изменить карточку. Остаток существующего товара здесь не меняется."""
    shop.require_mode(con)
    p = _clean_product(data)
    if p["barcode"]:
        other = con.execute("SELECT id FROM products WHERE barcode=?", (p["barcode"],)).fetchone()
        if other and other["id"] != p["id"]:
            raise DomainError("barcode_taken")
    if p["id"] is None:
        product_id = con.execute(
            "INSERT INTO products(name, barcode, unit, price, cost, min_qty, active, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (p["name"], p["barcode"], p["unit"], p["price"], p["cost"], p["min_qty"], int(p["active"]), shop.now()),
        ).lastrowid
        if p["initial_qty"]:
            _document(shop, con, user_id, "receipt", "", [(product_id, p["initial_qty"], p["initial_qty"] * p["cost"])])
            add_batch(shop, con, product_id, p["initial_qty"], p["cost"])
    else:
        old = get_product(con, p["id"], active=False)
        if old["unit"] != p["unit"] and con.execute(
            "SELECT 1 FROM batches WHERE product_id=? UNION SELECT 1 FROM sale_items WHERE product_id=?",
            (p["id"], p["id"]),
        ).fetchone():
            raise DomainError("unit_locked")
        product_id = p["id"]
        con.execute(
            "UPDATE products SET name=?, barcode=?, unit=?, price=?, cost=?, min_qty=?, active=? WHERE id=?",
            (p["name"], p["barcode"], p["unit"], p["price"], p["cost"], p["min_qty"], int(p["active"]), product_id),
        )
    return {"id": product_id}


# ---- складские документы
def _document(shop: Shop, con, user_id: int, kind: str, note: str, lines: list[tuple[int, int, int]]) -> int:
    if any(abs(cost) > MAX_COST_MILLI for _, _, cost in lines):
        raise DomainError("too_big")
    doc_id = con.execute(
        "INSERT INTO stock_docs(kind, day, created_at, user_id, note) VALUES(?,?,?,?,?)",
        (kind, shop.today(), shop.now(), user_id, note[:200]),
    ).lastrowid
    con.executemany(
        "INSERT INTO stock_lines(doc_id, product_id, qty, cost_milli) VALUES(?,?,?,?)",
        [(doc_id, *line) for line in lines],
    )
    return doc_id


def receipt(shop: Shop, con, user_id: int, lines: list[dict]) -> dict:
    shop.require_mode(con)
    doc = []
    for ln in lines:
        p = get_product(con, ln["product_id"])
        check_qty(p["unit"], ln["qty"])
        if not 0 <= ln["cost"] <= money.MAX_PRICE:
            raise DomainError("bad_price")
        price = p["price"] if ln["price"] is None else ln["price"]
        if not 0 <= price <= money.MAX_PRICE:
            raise DomainError("bad_price")
        con.execute("UPDATE products SET cost=?, price=? WHERE id=?", (ln["cost"], price, p["id"]))
        add_batch(shop, con, p["id"], ln["qty"], ln["cost"])
        doc.append((p["id"], ln["qty"], ln["qty"] * ln["cost"]))
    return {"doc_id": _document(shop, con, user_id, "receipt", "", doc)}


def writeoff(shop: Shop, con, user_id: int, lines: list[dict], note: str) -> dict:
    shop.require_mode(con)
    doc = []
    for ln in lines:
        p = get_product(con, ln["product_id"], active=False)
        check_qty(p["unit"], ln["qty"])
        taken, missing = consume(con, p["id"], ln["qty"])
        if missing:  # списать больше остатка нельзя даже при разрешённой продаже в минус
            raise DomainError("no_stock", product_id=p["id"], stock=stock_of(con, p["id"]))
        doc.append((p["id"], -ln["qty"], -sum(q * c for _, q, c in taken)))
    return {"doc_id": _document(shop, con, user_id, "writeoff", note, doc)}


def inventory(shop: Shop, con, user_id: int, lines: list[dict]) -> dict:
    shop.require_mode(con)
    doc, changes = [], []
    for ln in lines:
        p = get_product(con, ln["product_id"], active=False)
        check_qty(p["unit"], ln["counted"], allow_zero=True)
        diff = ln["counted"] - stock_of(con, p["id"])
        if diff > 0:  # излишек — по цене последнего прихода
            add_batch(shop, con, p["id"], diff, p["cost"])
            doc.append((p["id"], diff, diff * p["cost"]))
        elif diff < 0:
            taken, _ = consume(con, p["id"], -diff)
            doc.append((p["id"], diff, -sum(q * c for _, q, c in taken)))
        changes.append({"product_id": p["id"], "diff": diff})
    return {"doc_id": _document(shop, con, user_id, "inventory", "", doc), "changes": changes}
