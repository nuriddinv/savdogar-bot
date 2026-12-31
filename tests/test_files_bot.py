import asyncio
import gzip
import sqlite3
from io import BytesIO
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from openpyxl import Workbook, load_workbook

from app import api, backup, excel
from app.errors import DomainError
from app.main import WEBHOOK_PATH, add_webhook
from conftest import OWNER, SELLER, World
from test_api import Recorder, settings


def refused(path):
    with pytest.raises(DomainError) as e:
        backup.validate(path)
    return e.value.extra["reason"]


def test_backup_restore_roundtrip(world, tmp_path):
    pid = world.product()
    copy = backup.make_copy(world.shop, tmp_path / "copy.db")
    assert backup.validate(copy)["products"] == 1
    world.sell([(pid, 1000)])
    safety = backup.restore(world.shop, copy, world.owner)
    assert world.scalar("SELECT COUNT(*) FROM sales") == 0 and world.stock(pid) == 10_000
    assert backup.validate(safety)["sales"] == 1
    assert world.shop.user(OWNER)["role"] == "owner"
    world.sell([(pid, 1000)])  # база после подмены рабочая


def test_restore_keeps_access_for_current_owner(world, tmp_path):
    other = World(tmp_path / "other" / "shop.db")
    other.shop.start(OWNER, "x")
    with other.shop.tx() as con:
        con.execute("UPDATE users SET id=777 WHERE id=?", (OWNER,))
    foreign = backup.make_copy(other.shop, tmp_path / "foreign.db")
    backup.restore(world.shop, foreign, world.owner)
    assert world.shop.owner()["id"] == OWNER and world.shop.user(777) is None


def test_bad_backups_are_refused(world, tmp_path):
    good = backup.make_copy(world.shop, tmp_path / "good.db").read_bytes()
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"hello, this is not a database")
    assert refused(bad) == "header"
    bad.write_bytes(good[:100] + b"\x00" * (len(good) - 100))
    assert refused(bad) in ("corrupt", "integrity", "schema")
    bad.write_bytes(good[:4096])
    assert refused(bad) in ("corrupt", "integrity", "schema")
    bad.write_bytes(good)
    con = sqlite3.connect(bad)
    con.execute("CREATE TRIGGER evil AFTER INSERT ON sales BEGIN UPDATE users SET role='owner'; END")
    con.commit()
    con.close()
    assert refused(bad) == "schema"
    bad.write_bytes(good)
    con = sqlite3.connect(bad)
    con.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    con.commit()
    con.close()
    assert refused(bad) == "version"
    with pytest.raises(DomainError):
        backup.restore(world.shop, bad, world.owner)
    assert world.shop.owner()["id"] == OWNER


def sheet(*rows):
    book = Workbook()
    book.active.append(["barcode", "name", "unit", "price", "cost", "stock", "min"])
    for row in rows:
        book.active.append(list(row))
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def test_import_preview_then_apply(world):
    pid = world.product("Choy", barcode="111", price=200, cost=100)
    data = sheet(["111", "Choy yangi", "pcs", 2.5, 9, 99, 0], ["222", "Guruch", "kg", "1,20", 1, 3.5, 1])
    result = excel.preview(world.shop, data)
    assert (result["new"], result["update"], result["errors"]) == (1, 1, [])
    assert world.scalar("SELECT COUNT(*) FROM products") == 1  # предпросмотр ничего не пишет
    excel.apply(world.shop, OWNER, "import_abcdef01", data)
    excel.apply(world.shop, OWNER, "import_abcdef01", data)
    assert world.scalar("SELECT COUNT(*) FROM products") == 2
    assert world.scalar("SELECT price FROM products WHERE id=?", pid) == 250
    assert world.scalar("SELECT cost FROM products WHERE id=?", pid) == 100 and world.stock(pid) == 10_000
    assert world.scalar("SELECT qty_left FROM batches ORDER BY id DESC LIMIT 1") == 3500


def test_import_reports_row_errors(world):
    data = sheet(
        ["1", "=HYPERLINK(\"x\")", "pcs", 1], ["2", "@cmd", "pcs", 1], ["3", "Ok", "litr", 1],
        ["4", "Ok", "pcs", -5], ["5", "Ok", "pcs", 1.005], ["6", "A", "pcs", 1], ["6", "B", "pcs", 1],
    )
    result = excel.preview(world.shop, data)
    assert result["errors"] == [(2, "formula"), (3, "name"), (4, "unit"), (5, "price"), (6, "price"), (8, "duplicate")]
    with pytest.raises(DomainError):
        excel.apply(world.shop, OWNER, "import_abcdef02", data)
    assert world.scalar("SELECT COUNT(*) FROM products") == 0
    for junk in (b"not excel", b"x" * (excel.MAX_FILE + 1)):
        with pytest.raises(DomainError):
            excel.preview(world.shop, junk)


def test_export_neutralises_formulas(world):
    world.product("=1+1", price=250, cost=100)
    data = excel.export(world.shop, list("ABCDEFG"))
    row = [c for c in load_workbook(BytesIO(data)).active[2]]
    assert row[1].value == "'=1+1" and row[1].data_type == "s" and row[3].value == 2.5
    again = excel.preview(world.shop, data)
    assert again["errors"] == [] and again["rows"][0]["name"] == "=1+1" and again["update"] == 1


class FakeDispatcher:
    def __init__(self):
        self.seen = []

    async def feed_update(self, bot, update):
        self.seen.append(update.update_id)


def test_webhook_secret_and_duplicate_updates(world, tmp_path):
    async def main():
        app = api.make_app(world.shop, settings(tmp_path), Recorder(world.shop))
        dispatcher = FakeDispatcher()
        add_webhook(app, world.shop, settings(tmp_path), None, dispatcher)
        async with TestClient(TestServer(app)) as client:
            post = lambda secret: client.post(
                WEBHOOK_PATH, json={"update_id": 7}, headers={"X-Telegram-Bot-Api-Secret-Token": secret})
            assert (await post("wrong")).status == 401
            assert (await post("s" * 32)).status == 200
            assert (await post("s" * 32)).status == 200
        assert dispatcher.seen == [7]

    asyncio.run(main())


def test_bot_flows_through_real_dispatcher(world, tmp_path):
    """Обновления прогоняются через настоящий Dispatcher; сеть подменена."""
    from aiogram import Bot
    from aiogram.client.session.base import BaseSession
    from aiogram.types import Update

    from app.bot import build_dispatcher

    sent = []

    class Session(BaseSession):
        async def close(self):
            pass

        async def make_request(self, bot, method, timeout=None):
            sent.append(method)
            if type(method).__name__ == "GetFile":
                from aiogram.types import File

                return File(file_id="f", file_unique_id="u", file_path="p")
            return True

        async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):
            yield upload["data"]

    pid = world.product()
    copy = backup.make_copy(world.shop, tmp_path / "copy.db")
    world.sell([(pid, 1000)])
    upload = {"data": copy.read_bytes()}
    bot = Bot("123456:" + "A" * 35, session=Session())
    notifier = Recorder(world.shop)
    dispatcher = build_dispatcher(world.shop, settings(tmp_path), notifier)
    counter = iter(range(1, 100))

    def who(uid):
        return {"id": uid, "is_bot": False, "first_name": "N", "language_code": "uz"}

    def message(uid, **fields):
        n = next(counter)
        return {"update_id": n, "message": {
            "message_id": n, "date": 0, "chat": {"id": uid, "type": "private"}, "from": who(uid), **fields}}

    def click(uid, data):
        n = next(counter)
        return {"update_id": n, "callback_query": {
            "id": str(n), "from": who(uid), "chat_instance": "c", "data": data,
            "message": {"message_id": 1, "date": 1, "chat": {"id": uid, "type": "private"}, "text": "x"}}}

    async def feed(update):
        sent.clear()
        await dispatcher.feed_update(bot, Update.model_validate(update, context={"bot": bot}))
        return " | ".join(getattr(m, "text", None) or "" for m in sent)

    document = {"file_id": "f", "file_unique_id": "u", "file_name": "dokon.db", "file_size": 1000}

    async def main():
        start = {"text": "/start", "entities": [{"type": "bot_command", "offset": 0, "length": 6}]}
        assert "эгасисиз" in await feed(message(OWNER, **start))
        assert "Рухсат йўқ" in await feed(message(999, **start))
        await feed(message(SELLER, document=document))
        assert not list((tmp_path / "pending").glob("*"))
        assert "Тиклансинми" in await feed(message(OWNER, document=document))
        button = next(m for m in sent if getattr(m, "reply_markup", None)).reply_markup.inline_keyboard[0][0]
        await feed(click(SELLER, button.callback_data))
        assert world.scalar("SELECT COUNT(*) FROM sales") == 1
        assert "База тикланди" in await feed(click(OWNER, button.callback_data))
        assert world.scalar("SELECT COUNT(*) FROM sales") == 0
        assert "эскирган" in await feed(click(OWNER, button.callback_data))

        packed = {**document, "file_name": "savdogar.db.gz"}
        plain, upload["data"] = upload["data"], gzip.compress(upload["data"])
        assert "Тиклансинми" in await feed(message(OWNER, document=packed))
        button = next(m for m in sent if getattr(m, "reply_markup", None)).reply_markup.inline_keyboard[0][0]
        assert "База тикланди" in await feed(click(OWNER, button.callback_data))
        upload["data"] = plain  # не gzip
        await feed(message(OWNER, document=packed))
        assert not list((tmp_path / "pending").glob("*"))

        upload["data"] = sheet(["555", "Non", "pcs", 1, 0.5, 4, 0])
        excel_file = {**document, "file_name": "goods.xlsx"}
        assert "Янги маҳсулотлар: 1" in await feed(message(OWNER, document=excel_file))
        button = next(m for m in sent if getattr(m, "reply_markup", None)).reply_markup.inline_keyboard[0][0]
        assert "Юкланди" in await feed(click(OWNER, button.callback_data))
        assert world.scalar("SELECT COUNT(*) FROM products WHERE barcode='555'") == 1

        command = lambda text: {"text": text, "entities": [{"type": "bot_command", "offset": 0, "length": len(text)}]}
        await feed(message(OWNER, **command("/backup")))
        await feed(message(OWNER, **command("/export")))
        assert [name.rsplit(".", 1)[1] for _, name, _ in notifier.files] == ["db", "xlsx"]
        assert "эгаси учун" in await feed(message(SELLER, **command("/backup")))
        assert "Тилни танланг" in await feed(message(SELLER, **command("/lang")))
        assert "Язык сохранён" in await feed(click(SELLER, "lang:ru"))
        assert world.shop.user(SELLER)["lang"] == "ru"

    asyncio.run(main())
