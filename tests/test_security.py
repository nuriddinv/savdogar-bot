"""Атаки, найденные при проверке безопасности: каждая должна оставаться закрытой."""
import asyncio
import io
import sqlite3
import zipfile

import pytest

from app import backup, db, excel, reports, sales
from app.config import SettingsError, load_settings
from app.core import Shop
from app.errors import DomainError
from app.notify import split_text
from conftest import OWNER, SELLER
from test_api import run


def refused(code, action):
    with pytest.raises(DomainError) as info:
        action()
    assert info.value.code == code


# ---- поддельная копия базы
@pytest.mark.parametrize("sql", [
    "CREATE TRIGGER sqlitexbad AFTER INSERT ON updates BEGIN UPDATE users SET role='owner'; END",
    "CREATE TRIGGER bad AFTER INSERT ON updates BEGIN UPDATE users SET role='owner'; END",
    "CREATE VIEW sqlitexview AS SELECT 1",
    "CREATE TABLE sqlitextable(a)",
    "INSERT INTO meta VALUES('round_step','0')",
    "INSERT INTO meta VALUES('round_step','abc')",
    "INSERT INTO meta VALUES('evil','1')",
    "UPDATE meta SET value='1' WHERE key='schema_version'",
    "UPDATE products SET price='abc'",
    "UPDATE products SET cost=999999999999999",
    "UPDATE sales SET weight=0",
    "UPDATE sales SET day='x'",
    "UPDATE sale_items SET qty=0",
    "UPDATE sales SET created_at=9999999999999999",
    "UPDATE sqlite_sequence SET seq=9223372036854775807",
    "UPDATE customers SET name=CAST('x' AS BLOB)",
])
def test_forged_backup_is_refused(world, tmp_path, sql):
    pid = world.product()
    world.sell([(pid, 1000)], "debt", customer={"name": "Ali", "phone": ""})
    copy = backup.make_copy(world.shop, tmp_path / "copy.db")
    backup.validate(copy)
    con = sqlite3.connect(copy)
    con.execute(sql if "INSERT INTO meta" not in sql else sql.replace("INSERT", "REPLACE", 1))
    con.commit()
    con.close()
    refused("bad_backup", lambda: backup.restore(world.shop, copy, world.owner))
    assert world.shop.owner()["id"] == OWNER


def test_restore_drops_forged_service_rows(world, tmp_path):
    copy = backup.make_copy(world.shop, tmp_path / "copy.db")
    con = sqlite3.connect(copy)
    con.execute("INSERT INTO closes(day,created_at,report,last_sale,last_return,last_payment) "
                "VALUES('2026-03-09',1,'{}',0,0,0)")
    con.execute("INSERT INTO updates VALUES(777,1)")
    con.commit()
    con.close()
    world.shop.claim_update(5)
    backup.restore(world.shop, copy, world.owner)
    assert reports.unsent(world.shop) == []
    assert world.shop.claim_update(777) and not world.shop.claim_update(5)


def old_database(path):
    """База первой версии с одной продажей."""
    con = sqlite3.connect(path, isolation_level=None)
    db._create(con)
    con.execute("INSERT INTO meta VALUES('mode','uzs')")
    con.execute("INSERT INTO users(id,role,name,created_at) VALUES(?,'owner','Ega',1)", (OWNER,))
    con.execute("INSERT INTO products VALUES(1,'Choy',NULL,'pcs',5000,3000,0,1,1)")
    con.execute("INSERT INTO batches VALUES(1,1,5000,4000,3000,1)")
    con.execute("INSERT INTO sales VALUES(1,'2026-03-10',1773126000,?,'Ega','cash_uzs','uzs',NULL,5000,0,5000,"
                "500000000,3000000,NULL)", (OWNER,))
    con.execute("INSERT INTO sale_items VALUES(1,1,1,'Choy','pcs',1000,5000,NULL,500000000,3000000)")
    con.execute("INSERT INTO allocations VALUES(1,1,1,1,1000,0,3000)")
    con.close()


def test_old_database_and_old_copy_still_work(world, tmp_path):
    old = tmp_path / "old.db"
    old_database(old)
    assert backup.validate(old)["sales"] == 1
    backup.restore(world.shop, old, world.owner)
    live = tmp_path / "live.db"
    old_database(live)
    for shop in (world.shop, Shop(live, clock=world.clock)):
        with shop.session() as con:
            view = sales.sale_view(shop, con, 1, True, viewer=world.owner)
            assert db.schema_signature(con) == db.reference_signatures()["2"]
        assert view["items"][0]["discount_uzs"] == 0 and view["items"][0]["sum_uzs"] == 5000


# ---- себестоимость
def test_seller_cannot_probe_cost(world, tmp_path):
    target = world.product(name="A", price=200, cost=190)
    other = world.product(name="B", qty=1000)
    list_uzs = 200 * 12800 // 100

    async def scenario(post, client, notifier):
        async def sell(op, lines):
            body = {"op_id": f"probe-{op:06d}", **world.body(lines)}
            return (await post("sale", body, user=SELLER))[1].get("error", {}).get("code")

        # прежняя уловка: вторая строка без остатка отвечала no_stock, только если первая не ниже себестоимости
        for n, price in enumerate((list_uzs * 91 // 100, list_uzs)):
            assert await sell(n, [(target, 1000, price), (other, 5000)]) == "no_stock"
        assert await sell(10, [(target, 1000, list_uzs * 80 // 100)]) == "discount_limit"
        answers = [await sell(100 + n, [(target, 1000, list_uzs * 91 // 100)]) for n in range(11)]
        assert answers == ["below_cost"] * 10 + ["discount_blocked"]
        await asyncio.sleep(0)
        assert sum("таннарх" in text for _, text in notifier.texts) == 2
        assert await sell(200, [(target, 1000)]) is None  # по обычной цене продавать можно
        world.clock.days(1)
        world.shop.set_rate(world.owner, 12800)
        assert await sell(300, [(target, 1000, list_uzs * 91 // 100)]) == "below_cost"
        assert world.scalar("SELECT COUNT(*) FROM sales") == 1

    run(world, tmp_path, scenario)


def test_discount_limit_is_for_sellers_only(world):
    pid = world.product(price=200, cost=100)
    price = 200 * 12800 // 100
    world.sell([(pid, 1000, price * 9 // 10)], user=world.seller)
    refused("discount_limit", lambda: world.sell([(pid, 1000, price * 9 // 10 - 1)], user=world.seller))
    world.shop.save_settings(1000, False, 0)
    world.sell([(pid, 1000, price)], user=world.seller)
    refused("discount_limit", lambda: world.sell([(pid, 1000, price - 1)], user=world.seller))
    sale = world.sell([(pid, 2000, price // 2)])
    assert sale["items"][0]["discount_uzs"] == price and sale["items"][0]["sum_uzs"] == price
    assert reports.period(world.shop, "day")["discounts_uzs"] == price + price // 10


# ---- возвраты, долги, закрытие дня
def test_seller_returns_only_own_receipts_of_today(world, tmp_path):
    pid = world.product()
    owners, own, late = (world.sell([(pid, 1000)], user=u) for u in (world.owner, world.seller, world.seller))

    async def scenario(post, client, notifier):
        async def back(op, sale, user):
            body = {"op_id": f"back-{op:06d}", "sale_id": sale["sale_id"],
                    "lines": [{"item_id": sale["items"][0]["id"], "qty": 1000}]}
            return await post("return", body, user=user)

        assert (await back(1, owners, SELLER))[1]["error"]["code"] == "return_owner_only"
        assert not (await post("sales/get", {"sale_id": owners["sale_id"]}, user=SELLER))[1]["can_return"]
        for _ in range(2):  # повтор того же запроса не шлёт второе сообщение
            assert (await back(2, own, SELLER))[0] == 200
        await asyncio.sleep(0)
        assert len(notifier.texts) == 1 and "Sotuvchi" in notifier.texts[0][1]
        view = (await post("sales/get", {"sale_id": own["sale_id"]}))[1]
        assert view["returns"][0]["who"] == "Sotuvchi" and view["can_return"]
        world.clock.days(1)
        assert (await back(3, late, SELLER))[0] == 403
        assert (await back(4, late, OWNER))[0] == 200

    run(world, tmp_path, scenario)


def test_debt_history_names_who_took_money(world):
    pid = world.product()
    sale = world.sell([(pid, 1000)], "debt", customer={"name": "Ali", "phone": ""}, user=world.seller)
    world.pay(sale["customer_id"], 50, "usd")
    card = sales.debt_card(world.shop, sale["customer_id"])
    assert {(h["kind"], h["who"]) for h in card["history"]} == {("sale", "Sotuvchi"), ("payment", "Ega")}


def test_seller_cannot_flood_owner_with_closes(world, tmp_path):
    pid = world.product()

    async def scenario(post, client, notifier):
        for n in range(20):
            assert (await post("day/close", {"op_id": f"flood-{n:06d}"}, user=SELLER))[0] == 200
        assert len(notifier.texts) == len(notifier.files) == 1
        world.sell([(pid, 1000)])
        assert (await post("day/close", {"op_id": "flood-again"}, user=SELLER))[1]["error"]["code"] == "close_too_soon"
        assert (await post("day/close", {"op_id": "owner-again"}))[0] == 200
        assert len(notifier.files) == 2 and world.scalar("SELECT COUNT(*) FROM closes") == 2

    run(world, tmp_path, scenario)


# ---- владелец и приглашения
def test_owner_needs_code(tmp_path):
    shop = Shop(tmp_path / "a.db", owner_code="correct-code-123")
    assert shop.start(5, "A") == "need_code" and shop.start(5, "A", code="wrong") == "need_code"
    assert shop.start(5, "A", code="\u049b") == "need_code"
    assert shop.start(6, "B", code="correct-code-123") == "owner"
    assert shop.start(5, "A", code="correct-code-123") == "denied"  # код работает один раз


def test_owner_code_setting():
    env = {"BOT_TOKEN": "1:" + "A" * 35, "PUBLIC_URL": "https://x.example"}
    auto = load_settings(env).owner_code
    assert len(auto) == 20 and auto == load_settings(env).owner_code
    assert auto != load_settings({**env, "BOT_TOKEN": "2:" + "A" * 35}).owner_code
    assert load_settings({**env, "OWNER_CODE": "my-own-code-42"}).owner_code == "my-own-code-42"
    with pytest.raises(SettingsError):
        load_settings({**env, "OWNER_CODE": "1234"})


def test_disabled_seller_cannot_return_by_old_invite(world):
    token = world.shop.invite(OWNER)
    assert world.shop.start(SELLER, "S", token) == "seller"  # уже продавец: ссылка не израсходована
    world.shop.set_seller_active(SELLER, False)
    assert world.shop.start(SELLER, "S", token) == "bad_invite"


def test_dev_login_is_refused_behind_proxy(world, tmp_path):
    async def scenario(post, client, notifier):
        for extra in ({}, {"X-Forwarded-For": "8.8.8.8"}, {"X-Real-IP": "8.8.8.8"}, {"Via": "1.1 x"}):
            response = await client.post("/api/me", data="{}", headers={
                "Authorization": f"dev {OWNER}.{'k' * 16}", "Content-Type": "application/json", **extra})
            assert response.status == (401 if extra else 200)

    run(world, tmp_path, scenario, dev=True)


# ---- Excel и сообщения
def archive(sheet, name="xl/worksheets/sheet1.xml"):
    good = excel.Workbook()
    good.active.append(["a"])
    out, source = io.BytesIO(), io.BytesIO()
    good.save(source)
    with zipfile.ZipFile(source) as z, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for entry in z.infolist():
            data = z.read(entry)
            if entry.filename == "xl/worksheets/sheet1.xml":
                target.writestr(name, sheet)
            else:
                target.writestr(entry, data.replace(b"worksheets/sheet1.xml", name[3:].encode()))
    return out.getvalue()


SHEET = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>%s</sheetData></worksheet>'


@pytest.mark.parametrize("name", ["xl/worksheets/sheet1.xml", "xl/worksheets/sheet1.bin"])
@pytest.mark.parametrize("sheet", [
    SHEET % ("<row>" + "<c/>" * 1_700_000 + "</row>"),
    SHEET % ("<row><c/></row>" * 200_000),
    SHEET % ("<x/>" * 1_000_000),
    '<!DOCTYPE a [<!ENTITY b "bbbbbbbb">]>' + SHEET % "&b;",
])
def test_heavy_excel_is_refused_cheaply(world, sheet, name):
    import tracemalloc

    data = archive(sheet, name)
    assert len(data) < excel.MAX_FILE
    tracemalloc.start()
    refused("bad_file", lambda: excel.preview(world.shop, data))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 30 * 1024 * 1024, peak


def test_full_size_import_is_fast(world):
    import time

    book = excel.Workbook()
    book.active.append(["h"] * 7)
    for n in range(excel.MAX_ROWS):
        book.active.append([None, f"Маҳсулот номи узунроқ бўлса ҳам {n}", "дона", 2.5, 1.5, 10, 1])
    out = io.BytesIO()
    book.save(out)
    started = time.monotonic()
    assert excel.apply(world.shop, OWNER, "import_big1", out.getvalue()) == {"new": excel.MAX_ROWS, "update": 0}
    result = excel.preview(world.shop, out.getvalue())
    assert result["update"] == excel.MAX_ROWS and not result["errors"]
    assert time.monotonic() - started < 15


def test_long_report_is_split():
    text = "\n".join(f"{n} " + "x" * 120 for n in range(60)) + "\n" + "y" * 9000
    parts = split_text(text)
    assert len(parts) > 2 and all(0 < len(p) <= 3500 for p in parts)
    assert "\n".join(parts).startswith(text[:7000])
    assert split_text("a\n\nb") == ["a\n\nb"]
