"""Импорт и экспорт товаров в Excel."""
from __future__ import annotations

import zipfile
from decimal import Decimal
from io import BytesIO
from xml.parsers import expat

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from . import money, stock
from .core import Shop
from .errors import DomainError

MAX_FILE = 2 * 1024 * 1024
MAX_UNPACKED = 12 * 1024 * 1024
MAX_ENTRIES = 200
MAX_CELLS = 100           # в одной строке: openpyxl держит всю строку в памяти
MAX_ELEMENTS = 100_000    # вне строк таблицы: стили, общие строки
MAX_ROWS = 5000
COLUMNS = ("barcode", "name", "unit", "price", "cost", "stock", "min")
UNIT_NAMES = {"шт": "pcs", "дона": "pcs", "dona": "pcs", "кг": "kg"}
DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def _safe(value: str) -> str:
    value = ILLEGAL_CHARACTERS_RE.sub("", value)  # иначе один такой товар ломает весь экспорт
    return "'" + value if value.startswith(DANGEROUS) else value


def export(shop: Shop, headers: list[str]) -> bytes:
    with shop.session() as con:
        cfg = shop.require_mode(con)
        rows = con.execute(f"SELECT p.*, {stock.STOCK_SQL} AS stock FROM products p WHERE active=1 ORDER BY name")
        money_scale = 100 if cfg["mode"] == "usd" else 1
        book = Workbook()
        sheet = book.active
        sheet.append(headers)
        for r in rows:
            sheet.append([
                _safe(r["barcode"] or ""), _safe(r["name"]), r["unit"], Decimal(r["price"]) / money_scale,
                Decimal(r["cost"]) / money_scale, Decimal(r["stock"]) / money.QTY, Decimal(r["min_qty"]) / money.QTY,
            ])
            sheet.cell(sheet.max_row, 1).number_format = "@"
    for letter, width in zip("ABCDEFG", (18, 40, 8, 14, 14, 12, 12)):
        sheet.column_dimensions[letter].width = width
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def _number(value, scale: int, default: int | None = None) -> int:
    if value is None or value == "":
        if default is None:
            raise ValueError
        return default
    if isinstance(value, bool):
        raise ValueError
    try:
        number = Decimal(str(value).replace(" ", "").replace("\xa0", "").replace(",", ".")) * scale
        if not number.is_finite() or number < 0 or number > 10**12 or number != number.to_integral_value():
            raise ValueError
    except ArithmeticError:  # не число или слишком большое
        raise ValueError from None
    return int(number)


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if text.startswith("'") and text[1:].startswith(DANGEROUS):
        return text[1:]
    if text.startswith(DANGEROUS):
        raise ValueError
    return text


def _scan(stream) -> None:
    """Пройти XML потоком до openpyxl: он разбирает целиком и на вредном файле занял бы всю память."""
    rows = cells = others = depth = 0
    row_depth = None

    def start(name, attrs):
        nonlocal rows, cells, others, depth, row_depth
        depth += 1
        if row_depth is not None:
            cells += 1
            if cells > MAX_CELLS * 4:  # ячейка с формулой и значением — до четырёх элементов
                raise DomainError("bad_file", reason="cells")
        elif name.rpartition(":")[2] == "row":
            rows, cells, row_depth = rows + 1, 0, depth
            if rows > MAX_ROWS + 1:
                raise DomainError("bad_file", reason="rows")
        else:
            others += 1
            if others > MAX_ELEMENTS:
                raise DomainError("bad_file", reason="size")

    def end(name):
        nonlocal depth, row_depth
        if depth == row_depth:
            row_depth = None
        depth -= 1

    def doctype(*_):
        raise DomainError("bad_file", reason="doctype")

    parser = expat.ParserCreate()
    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.StartDoctypeDeclHandler = doctype
    while chunk := stream.read(64 * 1024):
        parser.Parse(chunk)
    parser.Parse(b"", True)


def _is_xml(stream) -> bool:
    while chunk := stream.read(4096):  # пробелов в начале может быть сколько угодно
        if head := chunk.lstrip(b"\xef\xbb\xbf\xff\xfe\x00 \t\r\n"):
            return head.startswith(b"<")
    return False


def _check_archive(data: bytes) -> None:
    with zipfile.ZipFile(BytesIO(data)) as z:
        entries = z.infolist()
        if len(entries) > MAX_ENTRIES or sum(i.file_size for i in entries) > MAX_UNPACKED:
            raise DomainError("bad_file", reason="size")
        for entry in entries:
            with z.open(entry) as stream:
                xml = _is_xml(stream)
            if xml:  # по содержимому, а не по имени: имя листа в архиве может быть любым
                with z.open(entry) as stream:
                    _scan(stream)


def _read(data: bytes):
    if len(data) > MAX_FILE:
        raise DomainError("bad_file", reason="size")
    try:
        _check_archive(data)
        book = load_workbook(BytesIO(data), read_only=True, data_only=False)
        rows = []
        for number, row in enumerate(book.active.iter_rows(max_col=len(COLUMNS)), start=1):
            if number > MAX_ROWS + 1:
                raise DomainError("bad_file", reason="rows")
            if number > 1:
                rows.append((number, [(c.value, c.data_type) for c in row]))
        book.close()
        return rows
    except DomainError:
        raise
    except Exception as exc:  # любой повреждённый файл
        raise DomainError("bad_file", reason="format") from exc


def preview(shop: Shop, data: bytes) -> dict:
    """-> {'rows': [...], 'errors': [(номер строки, код)], 'new': n, 'update': n}. Базу не меняет."""
    rows, errors, seen = [], [], set()
    content = _read(data)
    with shop.session() as con:
        cfg = shop.require_mode(con)
        scale = 100 if cfg["mode"] == "usd" else 1
        unnamed = {}  # товары без штрихкода по названию
        for r in con.execute("SELECT id, unit, name FROM products WHERE barcode IS NULL ORDER BY id"):
            unnamed.setdefault(r["name"].casefold(), r)
        for number, cells in content:
            cells += [(None, "n")] * (len(COLUMNS) - len(cells))
            values = [v for v, _ in cells]
            if all(v in (None, "") for v in values):
                continue
            if any(kind == "f" for _, kind in cells):
                errors.append((number, "formula"))
                continue
            try:
                field = "barcode"
                barcode = stock.norm_barcode(_text(values[0]))
                if barcode and not (barcode.isascii() and barcode.isalnum() and len(barcode) <= 32):
                    raise ValueError
                field = "name"
                name = " ".join(_text(values[1]).split())
                if not 1 <= len(name) <= 120:
                    raise ValueError
                field = "unit"
                unit = _text(values[2]).lower().rstrip(".") or "pcs"
                unit = UNIT_NAMES.get(unit, unit)
                if unit not in ("pcs", "kg"):
                    raise ValueError
                if barcode:
                    found = con.execute("SELECT id, unit FROM products WHERE barcode=?", (barcode,)).fetchone()
                else:
                    found = unnamed.get(name.casefold())
                field = "price"
                price = _number(values[3], scale)
                field = "cost"
                cost = _number(values[4], scale, 0)
                field = "stock"
                # у существующего товара остаток из файла не берём, а в экспорте он бывает отрицательным
                qty = 0 if found else _number(values[5], money.QTY, 0)
                field = "min"
                min_qty = _number(values[6], money.QTY, 0)
                if unit == "pcs" and (qty % money.QTY or min_qty % money.QTY):
                    raise ValueError
                if qty > money.MAX_QTY or min_qty > money.MAX_QTY or max(price, cost) > money.MAX_PRICE:
                    raise ValueError
            except ValueError:
                errors.append((number, field))
                continue
            key = barcode or name.casefold()
            if key in seen:
                errors.append((number, "duplicate"))
                continue
            seen.add(key)
            if found and found["unit"] != unit:
                errors.append((number, "unit"))
                continue
            rows.append({
                "id": found["id"] if found else None, "barcode": barcode, "name": name, "unit": unit,
                "price": price, "cost": cost, "initial_qty": qty, "min_qty": min_qty, "active": True,
            })
    new = sum(r["id"] is None for r in rows)
    return {"rows": rows, "errors": errors, "new": new, "update": len(rows) - new}


def apply(shop: Shop, user_id: int, op_id: str, data: bytes) -> dict:
    """Применить файл без ошибок. У существующих товаров остаток и себестоимость не меняются."""
    import hashlib

    result = preview(shop, data)

    def action(con):
        if result["errors"] or not result["rows"]:
            raise DomainError("bad_file", reason="rows")
        for row in result["rows"]:
            row = dict(row)
            if row["id"] is not None:
                row["cost"] = stock.get_product(con, row["id"], active=False)["cost"]
            stock.save_product(shop, con, user_id, row)
        return {"new": result["new"], "update": result["update"]}

    return shop.operation(user_id, "import", op_id, {"file": hashlib.sha256(data).hexdigest()}, action)
