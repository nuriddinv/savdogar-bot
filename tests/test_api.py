import asyncio
import hashlib
import hmac
import json
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import api
from app.config import Settings, SettingsError, load_settings
from app.core import Shop
from app.notify import Notifier
from conftest import OWNER, SELLER, World

TOKEN = "123456:" + "A" * 35


def init_data(user_id, age=0, token=TOKEN, now=None, **extra):
    data = {"auth_date": str(int(now - age)), "user": json.dumps({"id": user_id}), **extra}
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


class Recorder(Notifier):
    def __init__(self, shop):
        super().__init__(shop)
        self.texts, self.files, self.broken = [], [], False

    async def send_text(self, chat_id, text):
        if self.broken:
            raise ConnectionError
        self.texts.append((chat_id, text))

    async def send_file(self, chat_id, path, filename, caption):
        self.files.append((chat_id, filename, path.read_bytes()[:16]))


def settings(tmp_path, dev=False):
    return Settings(token=TOKEN, owner_id=None, tz="Asia/Tashkent", data_dir=tmp_path, host="127.0.0.1",
                    port=0, base_url="", webhook_secret="s" * 32, dev=dev, dev_key="k" * 16 if dev else "")


def run(world, tmp_path, scenario, dev=False):
    async def main():
        notifier = Recorder(world.shop)
        app = api.make_app(world.shop, settings(tmp_path, dev), notifier)
        async with TestClient(TestServer(app)) as client:
            async def post(path, body=None, user=OWNER, header=None, raw=None):
                auth = header or "tma " + init_data(user, now=world.clock())
                response = await client.post(
                    f"/api/{path}", data=raw if raw is not None else json.dumps(body or {}),
                    headers={"Authorization": auth, "Content-Type": "application/json"})
                return response.status, await response.json()

            await scenario(post, client, notifier)

    asyncio.run(main())


def test_auth_rejects_forged_expired_and_stranger(world, tmp_path):
    async def scenario(post, client, notifier):
        now = world.clock()
        assert (await post("me"))[0] == 200
        for header, expected in [
            ("tma " + init_data(OWNER, now=now, token="1:" + "B" * 35), "unauthorized"),
            ("tma " + init_data(OWNER, now=now).replace(str(OWNER), str(SELLER)), "unauthorized"),
            ("tma " + init_data(OWNER, age=25 * 3600, now=now), "expired"),
            ("tma garbage", "unauthorized"),
            (f"dev {OWNER}", "unauthorized"),  # без DEV_MODE не работает
        ]:
            status, data = await post("me", header=header)
            assert (status, data["error"]["code"]) == (401, expected)
        assert (await post("me", user=999))[0] == 403
        assert (await post("me", header="tma " + init_data(OWNER, now=now, signature="x")))[0] == 200

    run(world, tmp_path, scenario)


def test_dev_mode_only_for_local_host(world, tmp_path):
    async def scenario(post, client, notifier):
        assert (await post("me", header=f"dev {OWNER}.{'k' * 16}"))[0] == 200
        for wrong in (f"dev {OWNER}", f"dev {OWNER}.", f"dev {OWNER}.kkk", "dev ." + "k" * 16):
            assert (await post("me", header=wrong))[0] == 401
        response = await client.post("/api/me", data="{}", headers={
            "Authorization": f"dev {OWNER}.{'k' * 16}", "Content-Type": "application/json", "Host": "evil.example"})
        assert response.status == 401

    run(world, tmp_path, scenario, dev=True)


def test_dev_mode_refuses_railway():
    with pytest.raises(SettingsError):
        load_settings({"DEV_MODE": "1", "RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app"})
    with pytest.raises(SettingsError):
        load_settings({"DEV_MODE": "1", "HOST": "0.0.0.0"})
    assert load_settings({"DEV_MODE": "1"}).host == "127.0.0.1"


def test_settings_messages():
    with pytest.raises(SettingsError, match="BOT_TOKEN"):
        load_settings({})
    with pytest.raises(SettingsError, match="PUBLIC_URL"):
        load_settings({"BOT_TOKEN": TOKEN})
    ok = load_settings({"BOT_TOKEN": TOKEN, "RAILWAY_PUBLIC_DOMAIN": "a.up.railway.app"})
    assert ok.base_url == "https://a.up.railway.app" and len(ok.webhook_secret) == 64


def test_seller_never_sees_cost(world, tmp_path):
    pid = world.product(price=987654, cost=456789, barcode="4780000000001")

    def assert_clean(data):
        text = json.dumps(data)
        for word in ("cost", "profit", "456789", "markup"):
            assert word not in text, text

    async def scenario(post, client, notifier):
        as_seller = lambda path, body=None: post(path, body, user=SELLER)
        for path, body in [("me", {}), ("products/list", {}), ("products/by_code", {"code": "4780000000001"})]:
            status, data = await as_seller(path, body)
            assert status == 200
            assert_clean(data)
        sale_body = {"op_id": "seller-sale-1", **world.body([(pid, 1000)])}
        status, sale = await as_seller("sale", sale_body)
        assert status == 200
        assert_clean(sale)
        for path, body in [("sale", sale_body), ("sales/list", {}), ("sales/get", {"sale_id": sale["sale_id"]}),
                           ("debts/list", {}),
                           ("return", {"op_id": "seller-ret-1", "sale_id": sale["sale_id"],
                                       "lines": [{"item_id": sale["items"][0]["id"], "qty": 1000}]}),
                           ("day/close", {"op_id": "seller-close"})]:
            status, data = await as_seller(path, body)
            assert status == 200, (path, data)
            assert_clean(data)
        cheap = {"op_id": "seller-cheap", **world.body([(pid, 1000, 1000)])}
        status, data = await as_seller("sale", cheap)
        assert status == 422 and data == {"error": {"code": "discount_limit", "product_id": pid}}
        for path in ("reports", "products/save", "receipt", "inventory", "writeoff", "users/list",
                     "users/invite", "users/active", "export", "settings/save", "setup", "rate/set"):
            assert (await as_seller(path))[0] == 403, path
        # отчёт с прибылью ушёл только владельцу
        assert {chat for chat, _ in notifier.texts} == {OWNER}
        assert {chat for chat, *_ in notifier.files} == {OWNER}

    run(world, tmp_path, scenario)
    assert world.shop.user(SELLER)


def test_disable_seller_applies_immediately(world, tmp_path):
    async def scenario(post, client, notifier):
        assert (await post("me", user=SELLER))[0] == 200
        assert (await post("users/active", {"user_id": SELLER, "active": False}))[0] == 200
        assert (await post("me", user=SELLER))[0] == 403

    run(world, tmp_path, scenario)


def test_strict_input_and_limits(world, tmp_path):
    pid = world.product()

    async def scenario(post, client, notifier):
        good = {"op_id": "strict-0001", **world.body([(pid, 1000)])}
        bad_line = {"product_id": pid, "qty": 1000.0, "price_uzs": None}
        for body in [{**good, "extra": 1}, {**good, "lines": [bad_line]}, {**good, "lines": []},
                     {**good, "lines": [{**bad_line, "qty": True}]}, {**good, "op_id": "x"},
                     {**good, "lines": good["lines"] * 2}, {k: val for k, val in good.items() if k != "method"}]:
            assert (await post("sale", body))[0] == 400, body
        for raw in ["[]", "not json", "[" * 5000]:
            assert (await post("me", raw=raw))[0] == 400
        status, data = await post("me", raw=" " * (70 * 1024))
        assert status == 413 and data["error"]["code"] == "too_large"
        assert world.stock(pid) == 10_000

    run(world, tmp_path, scenario)


def test_rate_limit(world, tmp_path):
    async def scenario(post, client, notifier):
        codes = [(await post("me"))[0] for _ in range(api.RATE_LIMIT + 1)]
        assert codes[-2:] == [200, 429]

    run(world, tmp_path, scenario)


def test_seller_confirms_rate_and_owner_is_told(world, tmp_path):
    world.clock.days(1)

    async def scenario(post, client, notifier):
        assert (await post("rate/confirm", user=SELLER))[1] == {"rate": 12800}
        await post("rate/confirm", user=SELLER)
        assert len(notifier.texts) == 1 and notifier.texts[0][0] == OWNER and "12800" in notifier.texts[0][1]

    run(world, tmp_path, scenario)


def test_close_day_retries_unsent_and_missed_days(world, tmp_path):
    pid = world.product()
    world.sell([(pid, 1000)])
    world.clock.days(1)

    async def scenario(post, client, notifier):
        notifier.broken = True
        await post("me")  # пропущенный вчерашний день закрыт, но отправка не удалась
        assert world.scalar("SELECT COUNT(*) FROM closes WHERE sent_at IS NULL") == 1
        notifier.broken = False
        assert (await post("day/close", {"op_id": "close-today-1"}))[0] == 200
        assert (await post("day/close", {"op_id": "close-today-1"}))[1]["duplicate"]
        assert len(notifier.texts) == 2 and len(notifier.files) == 1
        assert notifier.files[0][2].startswith(b"SQLite format 3")
        assert world.scalar("SELECT COUNT(*) FROM closes WHERE sent_at IS NULL") == 0

    run(world, tmp_path, scenario)


def test_static_and_health(world, tmp_path):
    async def scenario(post, client, notifier):
        assert (await client.get("/health")).status == 200
        page = await client.get("/")
        assert page.status == 200 and "script-src 'self'" in page.headers["Content-Security-Policy"]
        assert (await client.get("/js/main.js")).headers["Content-Type"].startswith(("text/javascript", "application/javascript"))
        assert (await client.get("/js/..%2F..%2Fapp%2Fconfig.py")).status in (403, 404)

    run(world, tmp_path, scenario)


def test_first_start_and_owner_id(tmp_path):
    shop = Shop(tmp_path / "a.db")
    assert shop.start(5, "A") == "owner" and shop.start(6, "B") == "denied" and shop.start(5, "A") == "owner"
    locked = Shop(tmp_path / "b.db", owner_id=42)
    assert locked.start(5, "A") == "denied" and locked.start(42, "Ega") == "owner"


def test_invite_is_single_use_and_expires(world):
    token = world.shop.invite(OWNER)
    assert world.shop.start(3003, "C", token) == "seller"
    assert world.shop.start(3004, "D", token) == "bad_invite"
    late = world.shop.invite(OWNER)
    world.clock.days(2)
    assert world.shop.start(3005, "E", late) == "bad_invite"
