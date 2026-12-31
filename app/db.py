"""SQLite: схема, соединения, транзакции."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE users(id INTEGER PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('owner','seller')),
  name TEXT NOT NULL, lang TEXT NOT NULL DEFAULT 'uz-Cyrl', active INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL);
CREATE TABLE invites(token_hash TEXT PRIMARY KEY, created_by INTEGER NOT NULL, expires_at INTEGER NOT NULL,
  used_by INTEGER);
CREATE TABLE rates(day TEXT PRIMARY KEY, rate INTEGER NOT NULL CHECK(rate>0), set_by INTEGER NOT NULL,
  set_at INTEGER NOT NULL);
CREATE TABLE products(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, barcode TEXT UNIQUE,
  unit TEXT NOT NULL CHECK(unit IN ('pcs','kg')), price INTEGER NOT NULL CHECK(price>=0),
  cost INTEGER NOT NULL CHECK(cost>=0), min_qty INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL);
CREATE TABLE batches(id INTEGER PRIMARY KEY AUTOINCREMENT, product_id INTEGER NOT NULL REFERENCES products(id),
  qty INTEGER NOT NULL, qty_left INTEGER NOT NULL CHECK(qty_left>=0), unit_cost INTEGER NOT NULL,
  created_at INTEGER NOT NULL);
CREATE INDEX batches_fifo ON batches(product_id, id) WHERE qty_left>0;
CREATE TABLE customers(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
  balance INTEGER NOT NULL DEFAULT 0 CHECK(balance>=0), created_at INTEGER NOT NULL);
CREATE TABLE sales(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, created_at INTEGER NOT NULL,
  user_id INTEGER NOT NULL, seller TEXT NOT NULL, method TEXT NOT NULL, mode TEXT NOT NULL, rate INTEGER,
  total_uzs INTEGER NOT NULL, total_usd INTEGER NOT NULL, paid INTEGER NOT NULL, weight INTEGER NOT NULL,
  cost_milli INTEGER NOT NULL, customer_id INTEGER REFERENCES customers(id));
CREATE INDEX sales_day ON sales(day);
CREATE TABLE sale_items(id INTEGER PRIMARY KEY AUTOINCREMENT, sale_id INTEGER NOT NULL REFERENCES sales(id),
  product_id INTEGER NOT NULL REFERENCES products(id), name TEXT NOT NULL, unit TEXT NOT NULL,
  qty INTEGER NOT NULL, price INTEGER NOT NULL, price_uzs INTEGER, weight INTEGER NOT NULL,
  cost_milli INTEGER NOT NULL);
CREATE INDEX sale_items_sale ON sale_items(sale_id);
CREATE TABLE allocations(id INTEGER PRIMARY KEY AUTOINCREMENT,
  sale_item_id INTEGER NOT NULL REFERENCES sale_items(id), product_id INTEGER NOT NULL,
  batch_id INTEGER REFERENCES batches(id), qty INTEGER NOT NULL, returned INTEGER NOT NULL DEFAULT 0,
  unit_cost INTEGER NOT NULL);
CREATE INDEX allocations_item ON allocations(sale_item_id);
CREATE INDEX allocations_open ON allocations(product_id) WHERE batch_id IS NULL;
CREATE TABLE returns(id INTEGER PRIMARY KEY AUTOINCREMENT, sale_id INTEGER NOT NULL REFERENCES sales(id),
  day TEXT NOT NULL, created_at INTEGER NOT NULL, user_id INTEGER NOT NULL, refund INTEGER NOT NULL,
  refund_uzs INTEGER NOT NULL, refund_usd INTEGER NOT NULL, debt_reduced INTEGER NOT NULL,
  cash_out_uzs INTEGER NOT NULL, cost_milli INTEGER NOT NULL);
CREATE TABLE return_items(id INTEGER PRIMARY KEY AUTOINCREMENT, return_id INTEGER NOT NULL REFERENCES returns(id),
  sale_item_id INTEGER NOT NULL REFERENCES sale_items(id), qty INTEGER NOT NULL);
CREATE TABLE stock_docs(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, day TEXT NOT NULL,
  created_at INTEGER NOT NULL, user_id INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '');
CREATE TABLE stock_lines(id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER NOT NULL REFERENCES stock_docs(id),
  product_id INTEGER NOT NULL REFERENCES products(id), qty INTEGER NOT NULL, cost_milli INTEGER NOT NULL);
CREATE TABLE payments(id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id INTEGER NOT NULL REFERENCES customers(id),
  day TEXT NOT NULL, created_at INTEGER NOT NULL, user_id INTEGER NOT NULL, currency TEXT NOT NULL,
  amount INTEGER NOT NULL, rate INTEGER, applied INTEGER NOT NULL);
CREATE TABLE ops(op_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL, hash TEXT NOT NULL,
  result TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE closes(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, created_at INTEGER NOT NULL,
  user_id INTEGER, report TEXT NOT NULL, last_sale INTEGER NOT NULL, last_return INTEGER NOT NULL,
  last_payment INTEGER NOT NULL, sent_at INTEGER);
CREATE TABLE updates(update_id INTEGER PRIMARY KEY, at INTEGER NOT NULL);
"""

# Обновления схемы по порядку. Новая база проходит тот же путь, поэтому отпечаток версии всегда один.
MIGRATIONS = {
    2: """
ALTER TABLE sale_items ADD COLUMN list_price INTEGER;
CREATE TABLE refusals(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
  product_id INTEGER NOT NULL, day TEXT NOT NULL, created_at INTEGER NOT NULL);
""",
}


def connect(path: Path | str) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA synchronous=FULL")
    con.execute("PRAGMA trusted_schema=OFF")
    return con


@contextmanager
def session(path: Path | str):
    con = connect(path)
    try:
        yield con
    finally:
        con.close()


@contextmanager
def tx(path: Path | str):
    """Одна операция = одна транзакция BEGIN IMMEDIATE."""
    with session(path) as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
        except BaseException:
            if con.in_transaction:  # при нехватке диска SQLite отменяет транзакцию сам
                con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")


def init(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with session(path) as con:
        con.execute("PRAGMA journal_mode=WAL")
    with tx(path) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone():
            _create(con)
        migrate(con)


def _run(con: sqlite3.Connection, script: str) -> None:
    for statement in script.split(";"):  # не executescript: он завершает транзакцию
        if statement.strip():
            con.execute(statement)


def _create(con: sqlite3.Connection) -> None:
    _run(con, SCHEMA)
    con.execute("INSERT INTO meta VALUES('schema_version', '1')")


def migrate(con: sqlite3.Connection, target: int = SCHEMA_VERSION) -> None:
    """Довести базу до версии target. Вызывать внутри транзакции."""
    version = int(con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
    if not 1 <= version <= SCHEMA_VERSION:
        raise RuntimeError(f"unsupported database schema version {version}")
    for number in range(version + 1, target + 1):
        _run(con, MIGRATIONS[number])
        con.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(number),))


def reference_signatures() -> dict[str, list[tuple]]:
    """Отпечатки всех версий схемы, которые мы умеем читать."""
    con = sqlite3.connect(":memory:", isolation_level=None)
    try:
        _create(con)
        out = {"1": schema_signature(con)}
        for number in range(2, SCHEMA_VERSION + 1):
            migrate(con, number)
            out[str(number)] = schema_signature(con)
        return out
    finally:
        con.close()


def schema_signature(con: sqlite3.Connection) -> list[tuple]:
    """Отпечаток схемы: по нему отличаем нашу копию базы от чужого или подправленного файла."""
    # ESCAPE обязателен: без него «_» совпадает с любым знаком и триггер sqliteXbad остался бы незамеченным
    rows = con.execute(
        r"SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite\_%' ESCAPE '\' "
        "OR type IN ('trigger','view') ORDER BY type, name"
    ).fetchall()
    return [(r[0], r[1], " ".join((r[2] or "").split())) for r in rows]
