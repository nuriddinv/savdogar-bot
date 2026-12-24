"""Ошибки, найденные при проверке: каждая закреплена тестом."""
from app import backup, excel, stock
from conftest import OWNER, SELLER
from test_api import run


def test_upc_a_and_ean13_are_the_same_product(world):
    pid = world.product(barcode="036000291452")
    for code in ("036000291452", "0036000291452"):
        assert [p["id"] for p in stock.list_products(world.shop, False, barcode=code)] == [pid]


def test_more_products_than_one_page(world, tmp_path):
    ids = [world.product(name=f"Tovar {i:03d}") for i in range(210)]

    async def scenario(post, client, notifier):
        _, first = await post("products/list")
        assert len(first["items"]) == api_page() and first["more"]
        _, found = await post("products/list", {"q": "tovar 209"})
        assert [p["id"] for p in found["items"]] == [ids[209]] and not found["more"]
        _, exact = await post("products/list", {"ids": [ids[209], ids[0]]})
        assert {p["id"] for p in exact["items"]} == {ids[0], ids[209]}
        assert (await post("products/list", {"ids": ["1"]}))[0] == 400

    run(world, tmp_path, scenario)


def api_page():
    from app import api
    return api.PAGE


def test_restore_does_not_bring_back_disabled_seller_or_invites(world, tmp_path):
    world.product()
    token = world.shop.invite(OWNER)
    copy = backup.make_copy(world.shop, tmp_path / "copy.db")
    world.shop.set_seller_active(SELLER, False)
    backup.restore(world.shop, copy, world.owner)
    assert world.shop.user(SELLER) is None
    assert world.shop.start(5555, "x", token) == "bad_invite"


def test_restore_on_new_server_keeps_sellers(world, tmp_path):
    from app.core import Shop

    copy = backup.make_copy(world.shop, tmp_path / "copy.db")
    fresh = Shop(tmp_path / "new" / "shop.db", clock=world.clock)
    fresh.start(OWNER, "Ega")
    backup.restore(fresh, copy, fresh.user(OWNER))
    assert fresh.user(SELLER)["role"] == "seller"


def test_close_day_says_when_report_was_not_sent_and_lists_low_stock(world, tmp_path):
    pid = world.product(name="Guruch", unit="kg", qty=1500, min_qty=2000)
    world.sell([(pid, 250)])

    async def scenario(post, client, notifier):
        notifier.broken = True
        assert (await post("day/close", {"op_id": "close-000001"}))[1]["sent"] is False
        notifier.broken = False
        assert (await post("day/close", {"op_id": "close-000001"}))[1]["sent"] is True
        assert "• Guruch: 1.25 кг" in notifier.texts[-1][1]

    run(world, tmp_path, scenario)


def test_opening_does_not_wait_for_telegram(world, tmp_path):
    import asyncio

    pid = world.product()
    world.sell([(pid, 1000)])
    world.clock.days(1)

    async def scenario(post, client, notifier):
        gate = asyncio.Event()

        async def slow(chat_id, text):
            await gate.wait()
        notifier.send_text = slow
        status, _ = await asyncio.wait_for(post("me"), 3)
        assert status == 200
        gate.set()

    run(world, tmp_path, scenario)


def test_import_accepts_local_unit_names(world):
    from io import BytesIO
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["h"] * 7)
    book.active.append(["", "Un", "кг", 1, 0.5, 2.5, 0])
    book.active.append(["", "Non", "дона", 1, 0.5, 2, 0])
    out = BytesIO()
    book.save(out)
    result = excel.preview(world.shop, out.getvalue())
    assert not result["errors"] and [r["unit"] for r in result["rows"]] == ["kg", "pcs"]


def test_webhook_is_set_even_if_get_me_fails(world, tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from app import api, main
    from test_api import Recorder, settings

    calls = []

    class Bot:
        async def get_me(self):
            raise ConnectionError

        async def set_webhook(self, url, **kw):
            calls.append(url)

        async def set_chat_menu_button(self, **kw):
            calls.append("menu")

    async def no_sleep(_):
        pass

    monkeypatch.setattr(main.asyncio, "sleep", no_sleep)
    cfg = settings(tmp_path)
    app = api.make_app(world.shop, cfg, Recorder(world.shop))
    dispatcher = SimpleNamespace(resolve_used_update_types=lambda: ["message"])
    asyncio.run(main._announce(app, cfg, Bot(), dispatcher))
    assert calls == [main.WEBHOOK_PATH, "menu"]
