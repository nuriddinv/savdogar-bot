"""Копия базы и восстановление."""
from __future__ import annotations

import gzip
import shutil
import sqlite3
import tempfile
import zlib
from pathlib import Path

from . import db, money
from .core import MODES, ROUND_STEPS, Shop
from .errors import DomainError

MAX_SIZE = 20 * 1024 * 1024  # предел скачивания файлов ботом Telegram
MAX_DB = 100 * 1024 * 1024   # база после распаковки
HEADER = b"SQLite format 3\x00"


def make_copy(shop: Shop, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    with shop.session() as src:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")  # один самодостаточный файл
        finally:
            dst.close()
    return target


def pack(copy: Path) -> Path:
    """Копию больше предела скачивания сжимаем: иначе бот не смог бы принять её обратно."""
    if copy.stat().st_size <= MAX_SIZE:
        return copy
    packed = copy.with_name(copy.name + ".gz")
    with copy.open("rb") as src, gzip.open(packed, "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst)
    return packed


def unpack(packed: Path, target: Path) -> None:
    """Распаковать присланный .db.gz с ограничением размера."""
    try:
        with gzip.open(packed, "rb") as src, target.open("wb") as dst:
            size = 0
            while chunk := src.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_DB:
                    raise DomainError("bad_backup", reason="size")
                dst.write(chunk)
    except (OSError, EOFError, zlib.error):
        raise DomainError("bad_backup", reason="corrupt") from None


MAX_ID = 10**12          # иначе подделанный счётчик не даст добавить новую запись
MAX_TIME = 4 * 10**9
METHODS = "('cash_uzs','cash_usd','card','debt')"
DAY = "GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'"
# строки, которых не бывает в исправной базе: на них сломались бы продажи, возвраты или отчёты
IMPOSSIBLE = {
    "users": f"id<1 OR length(name)>200 OR active NOT IN (0,1) OR created_at NOT BETWEEN 0 AND {MAX_TIME}",
    "rates": f"rate NOT BETWEEN 1 AND {money.MAX_RATE} OR NOT day {DAY}",
    "products": f"price>{money.MAX_PRICE} OR cost>{money.MAX_PRICE} OR min_qty NOT BETWEEN 0 AND {money.MAX_QTY} "
                "OR length(name)>200 OR length(barcode)>64 OR active NOT IN (0,1)",
    "batches": f"qty_left>{MAX_ID} OR unit_cost NOT BETWEEN 0 AND {money.MAX_PRICE}",
    "customers": "balance<0 OR length(name)>200 OR length(phone)>64",
    "sales": f"weight<=0 OR paid<=0 OR total_uzs<=0 OR total_usd<0 OR mode NOT IN ('usd','uzs') OR "
             f"(mode='usd' AND (rate IS NULL OR rate NOT BETWEEN 1 AND {money.MAX_RATE})) OR method NOT IN {METHODS} "
             f"OR NOT day {DAY} OR created_at NOT BETWEEN 0 AND {MAX_TIME} OR (method='debt' AND customer_id IS NULL)",
    "sale_items": f"qty NOT BETWEEN 1 AND {money.MAX_QTY} OR weight<=0 OR price<0 OR unit NOT IN ('pcs','kg') "
                  "OR length(name)>200",
    "allocations": "qty<0 OR returned<0 OR returned>qty OR unit_cost<0",
    "returns": f"refund<0 OR refund_uzs<0 OR refund_usd<0 OR NOT day {DAY} OR created_at NOT BETWEEN 0 AND {MAX_TIME}",
    "return_items": "qty<1",
    "payments": f"amount<1 OR NOT day {DAY} OR created_at NOT BETWEEN 0 AND {MAX_TIME}",
    "closes": f"NOT day {DAY} OR created_at NOT BETWEEN 0 AND {MAX_TIME}",
}


def _values_ok(con) -> bool:
    """Схема верна, но SQLite хранит в колонке любой тип: проверяем типы и границы значений."""
    tables = [r[0] for r in con.execute(r"SELECT name FROM sqlite_master WHERE type='table' "
                                        r"AND name NOT LIKE 'sqlite\_%' ESCAPE '\'")]
    for table in tables:
        wrong = [IMPOSSIBLE[table]] if table in IMPOSSIBLE else []
        for _, column, kind, notnull, _, pk in con.execute(f"PRAGMA table_info({table})").fetchall():
            allowed = f"'{kind.lower()}'" + ("" if notnull else ",'null'")
            wrong.append(f"typeof({column}) NOT IN ({allowed})")
            if pk and kind == "INTEGER" and table not in ("users", "updates"):
                wrong.append(f"{column} NOT BETWEEN 1 AND {MAX_ID}")
        if con.execute(f"SELECT 1 FROM {table} WHERE {' OR '.join(wrong)} LIMIT 1").fetchone():
            return False
    if con.execute(f"SELECT 1 FROM sqlite_sequence WHERE typeof(seq)<>'integer' OR seq>{MAX_ID} LIMIT 1").fetchone():
        return False
    meta = {r[0]: r[1] for r in con.execute("SELECT key, value FROM meta")}
    return (
        set(meta) <= {"schema_version", "mode", "round_step", "allow_negative", "seller_discount"}
        and meta.get("mode", MODES[0]) in MODES
        and meta.get("round_step", "1000") in map(str, ROUND_STEPS)
        and meta.get("allow_negative", "0") in ("0", "1")
        and meta.get("seller_discount", "0") in map(str, range(101))
    )


def validate(path: Path) -> dict:
    """Проверить присланный файл. -> краткая сводка, иначе DomainError('bad_backup')."""
    def fail(reason: str):
        raise DomainError("bad_backup", reason=reason)

    size = path.stat().st_size
    if not len(HEADER) < size <= MAX_DB:
        fail("size")
    with path.open("rb") as f:
        if f.read(len(HEADER)) != HEADER:
            fail("header")
    try:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            con.execute("PRAGMA trusted_schema=OFF")
            # сначала схема: триггеры и представления из чужого файла не допускаются
            signature = db.schema_signature(con)
            version = next((v for v, ref in db.reference_signatures().items() if ref == signature), None)
            if version is None:
                fail("schema")
            if [r[0] for r in con.execute("PRAGMA integrity_check").fetchall()] != ["ok"]:
                fail("integrity")
            if con.execute("PRAGMA foreign_key_check").fetchone():
                fail("integrity")
            stored = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if not stored or stored[0] != version:
                fail("version")
            if not _values_ok(con):
                fail("values")
            return {
                "products": con.execute("SELECT COUNT(*) FROM products").fetchone()[0],
                "sales": con.execute("SELECT COUNT(*) FROM sales").fetchone()[0],
                "last_day": con.execute("SELECT COALESCE(MAX(day),'-') FROM sales").fetchone()[0],
            }
        finally:
            con.close()
    except sqlite3.DatabaseError:
        fail("corrupt")


def restore(shop: Shop, source: Path, owner: dict) -> Path:
    """Заменить базу копией. Возвращает страховочную копию прежней базы."""
    validate(source)
    safety = make_copy(shop, shop.path.parent / "backups" / f"before-restore-{shop.now()}.db")
    with shop.session() as con:  # кому доступ открыт сейчас: старая копия не должна вернуть отключённых
        allowed = [r[0] for r in con.execute("SELECT id FROM users WHERE active=1")]
        shop_in_use = con.execute("SELECT 1 FROM sales UNION SELECT 1 FROM products LIMIT 1").fetchone()
        handled = [tuple(row) for row in con.execute("SELECT update_id, at FROM updates")]
    with tempfile.TemporaryDirectory(dir=shop.path.parent) as tmp:
        staged = Path(tmp) / "staged.db"
        shutil.copyfile(source, staged)
        # тот, кто восстанавливает, остаётся владельцем (правим до подмены, чтобы подмена была одна)
        with db.tx(staged) as con:
            db.migrate(con)
            # служебные записи — из живой базы: чужой файл не должен подсунуть отчёты или заглушить сообщения
            con.execute("DELETE FROM updates")
            con.executemany("INSERT INTO updates VALUES(?,?)", handled)
            con.execute("UPDATE closes SET sent_at=? WHERE sent_at IS NULL", (shop.now(),))
            con.execute("UPDATE users SET role='seller', active=0 WHERE role='owner' AND id<>?", (owner["id"],))
            con.execute("DELETE FROM invites")
            if shop_in_use:  # на новом пустом сервере продавцы берутся из копии
                con.execute(f"UPDATE users SET active=0 WHERE id NOT IN ({','.join('?' * len(allowed))})", allowed)
            con.execute(
                "INSERT INTO users(id, role, name, lang, created_at) VALUES(?,'owner',?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET role='owner', active=1",
                (owner["id"], owner["name"], owner["lang"], shop.now()),
            )
        src = sqlite3.connect(staged)
        try:
            with shop.session() as dst:
                src.backup(dst)  # одна транзакция в живой базе
                dst.execute("PRAGMA journal_mode=WAL")
        finally:
            src.close()
    for old in sorted(safety.parent.glob("before-restore-*.db"))[:-3]:
        old.unlink()
    return safety
