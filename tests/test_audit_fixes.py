"""Ошибки, найденные при проверке кода: каждая воспроизводилась до исправления."""
import asyncio
import gzip
import zipfile
from io import BytesIO

import pytest
from openpyxl import Workbook

from app import backup, excel, reports, stock
from app.core import REFUSALS_LIMIT
from app.errors import DomainError
from app.notify import Notifier
from conftest import SELLER

HEADERS = ["barcode", "name", "unit", "price", "cost", "stock", "min"]


@pytest.mark.parametrize("price", [0, 5000])
def test_blocked_seller_cannot_probe_cost_above_list_price(uzs, price):
    pid = uzs.product(price=price, cost=7777)
    for _ in range(REFUSALS_LIMIT):
        uzs.shop.note_refusal(SELLER, pid)
    for own in (7776, 7777, 9000):  # ответ не зависит от того, покрыта ли себестоимость
        with pytest.raises(DomainError) as exc:
            uzs.sell([(pid, 1000, own)], user=uzs.seller)
        assert exc.value.code == "discount_blocked"
    uzs.sell([(pid, 1000, 9000)])  # владельцу можно


def test_blocked_seller_may_still_raise_a_normal_price(uzs):
    pid = uzs.product(price=9000, cost=7777)
    for _ in range(REFUSALS_LIMIT):
        uzs.shop.note_refusal(SELLER, pid)
    uzs.sell([(pid, 1000, 10000)], user=uzs.seller)


def test_export_with_negative_stock_and_control_chars_imports_back(uzs):
    uzs.shop.save_settings(1000, True)
    pid = uzs.product(name="Choy\x01", price=1000, cost=1, qty=0, barcode="4780000000001")
    uzs.sell([(pid, 1000)])
    result = excel.preview(uzs.shop, excel.export(uzs.shop, HEADERS))
    assert (result["errors"], result["update"]) == ([], 1)


def test_huge_number_is_a_row_error():
    with pytest.raises(ValueError):
        excel._number("1e999999", 100)


def test_leading_spaces_do_not_hide_xml_from_the_scan():
    book, src, out = Workbook(), BytesIO(), BytesIO()
    book.active.append(["x"] * (excel.MAX_CELLS * 5))
    book.save(src)
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(out, "w") as b:
        for entry in a.namelist():
            data = a.read(entry)
            if "sheet1" in entry:
                data = b" " * 9000 + data[data.index(b"<worksheet"):]
            b.writestr(entry, data)
    with pytest.raises(DomainError) as exc:
        excel._read(out.getvalue())
    assert exc.value.extra["reason"] == "cells"


def test_stock_query_uses_index(world):
    with world.shop.session() as con:
        plan = " ".join(r[3] for r in con.execute(f"EXPLAIN QUERY PLAN SELECT {stock.STOCK_SQL} FROM products p"))
    assert "batches_fifo" in plan and "SCAN b" not in plan


def test_large_copy_is_packed_and_restored(world, tmp_path, monkeypatch):
    pid = world.product()
    copy = backup.make_copy(world.shop, tmp_path / "copy.db")
    assert backup.pack(copy) == copy
    monkeypatch.setattr(backup, "MAX_SIZE", 1000)
    packed = backup.pack(copy)
    assert packed.name == "copy.db.gz"
    backup.unpack(packed, tmp_path / "back.db")
    world.sell([(pid, 1000)])
    backup.restore(world.shop, tmp_path / "back.db", world.owner)
    assert world.stock(pid) == 10_000


def test_bad_archives_are_refused(tmp_path, monkeypatch):
    bad, big = tmp_path / "bad.gz", tmp_path / "big.gz"
    bad.write_bytes(b"not gzip")
    big.write_bytes(gzip.compress(b"0" * 3_000_000))
    monkeypatch.setattr(backup, "MAX_DB", 1_500_000)
    for path in (bad, big):
        with pytest.raises(DomainError):
            backup.unpack(path, tmp_path / "out.db")


def test_report_is_not_repeated_when_the_copy_fails(world):
    class Flaky(Notifier):
        texts, files, broken = 0, 0, True

        async def send_text(self, chat_id, text):
            self.texts += 1

        async def send_file(self, *args):
            if self.broken:
                raise OSError
            self.files += 1

    world.sell([(world.product(), 1000)])
    with world.shop.tx() as con:
        reports.close_day(world.shop, con, None, world.shop.today())
    notifier = Flaky(world.shop)

    async def scenario():
        assert not await notifier.flush_closes()
        notifier.broken = False
        assert await notifier.flush_closes()
        assert await notifier.flush_closes()

    asyncio.run(scenario())
    assert (notifier.texts, notifier.files) == (1, 1)
