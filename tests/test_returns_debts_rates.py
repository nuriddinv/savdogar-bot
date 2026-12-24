import pytest

from app import reports, sales
from app.errors import DomainError


def refunds_sum(world, sale_id, column="refund"):
    return world.scalar(f"SELECT SUM({column}) FROM returns WHERE sale_id=?", sale_id)


@pytest.mark.parametrize("method", ["cash_uzs", "cash_usd", "card", "debt"])
def test_partial_returns_add_up_exactly(world, method):
    a = world.product("A", price=33, cost=10, qty=20_000)
    b = world.product("B", price=71, cost=10, unit="kg", qty=20_000)
    customer = {"name": "Ali", "phone": ""} if method == "debt" else None
    sale = world.sell([(a, 7000), (b, 1333)], method, customer=customer)
    for i, q in [(0, 3000), (1, 1), (0, 1000), (1, 1000), (0, 3000), (1, 332)]:
        world.refund(sale, {i: q})
    assert refunds_sum(world, sale["sale_id"]) == sale["paid"]
    assert refunds_sum(world, sale["sale_id"], "refund_uzs") == sale["total_uzs"]
    assert refunds_sum(world, sale["sale_id"], "refund_usd") == sale["total_usd"]
    assert world.stock(a) == 20_000 and world.stock(b) == 20_000
    with pytest.raises(DomainError) as e:
        world.refund(sale, {0: 1000})
    assert e.value.code == "too_many_returned"
    if method == "debt":
        assert world.scalar("SELECT balance FROM customers") == 0


def test_return_goes_to_original_batches(world):
    pid = world.product(price=500, cost=100, qty=2000)
    world.receipt(pid, 3000, 150)
    sale = world.sell([(pid, 4000)])
    world.refund(sale, {0: 3000})
    with world.shop.session() as con:
        assert [r[0] for r in con.execute("SELECT qty_left FROM batches ORDER BY id")] == [1000, 3000]


def test_return_uses_rate_of_receipt_and_needs_no_today_rate(world):
    pid = world.product(price=100, cost=50)
    sale = world.sell([(pid, 1000)])
    world.clock.days(1)
    result = world.refund(sale, {0: 1000})
    assert result["cash_out_uzs"] == sale["total_uzs"] == 13000


def test_debt_return_reduces_debt_first(world):
    pid = world.product(price=1000, cost=100)
    sale = world.sell([(pid, 3000)], "debt", customer={"name": "Ali"})
    cid = sale["customer_id"]
    world.pay(cid, 2500, "usd")  # долг 3000 -> 500
    result = world.refund(sale, {0: 2000})
    assert result["debt_reduced"] == 500 and result["cash_out_uzs"] == (2000 - 500) * 12800 // 100
    assert world.scalar("SELECT balance FROM customers") == 0


def test_debt_in_sum_closes_to_exact_zero(world):
    pid = world.product(price=333, cost=100)
    cid = world.sell([(pid, 1000)], "debt", customer={"name": "Ali"})["customer_id"]
    world.shop.set_rate(world.owner, 12737)
    card = sales.debt_card(world.shop, cid)
    assert card["balance"] == 333 and card["full_uzs"] == 43000  # 42414.21 вверх
    with pytest.raises(DomainError) as e:
        world.pay(cid, 44000)
    assert e.value.code == "over_debt"
    part = world.pay(cid, 10000)
    assert part["applied"] == 78 and part["balance"] == 255
    assert world.pay(cid, sales.debt_card(world.shop, cid)["full_uzs"])["balance"] == 0
    with pytest.raises(DomainError):
        world.pay(cid, 1000)


def test_tiny_debt_remainder_can_be_closed(world):
    pid = world.product(price=101, cost=10)
    cid = world.sell([(pid, 1000)], "debt", customer={"name": "Ali"})["customer_id"]
    world.pay(cid, 100, "usd")
    assert world.pay(cid, 1000)["balance"] == 0


def test_uzs_debt(uzs):
    pid = uzs.product(price=5000, cost=1000)
    cid = uzs.sell([(pid, 1000)], "debt", customer={"name": "Ali"})["customer_id"]
    with pytest.raises(DomainError):
        uzs.pay(cid, 6000)
    assert uzs.pay(cid, 5000)["balance"] == 0


def test_rate_required_each_day_and_changes(world):
    pid = world.product()
    world.clock.days(1)
    with pytest.raises(DomainError) as e:
        world.sell([(pid, 1000)], expected=0)
    assert e.value.code == "rate_required"
    with pytest.raises(DomainError):
        world.shop.set_rate(world.seller, 13000)
    assert world.shop.confirm_rate(world.seller) == (12800, True)
    stale = world.body([(pid, 1000)])
    world.shop.set_rate(world.owner, 13000)
    with pytest.raises(DomainError) as e:
        world.op(world.owner, "sale", stale, lambda c: sales.sell(world.shop, c, world.owner, stale))
    assert e.value.code == "rate_changed" and e.value.extra == {"rate": 13000}
    assert world.sell([(pid, 1000)])["rate"] == 13000


def test_repayment_needs_rate(world):
    pid = world.product()
    cid = world.sell([(pid, 1000)], "debt", customer={"name": "Ali"})["customer_id"]
    world.clock.days(1)
    with pytest.raises(DomainError) as e:
        world.pay(cid, 100, "usd")
    assert e.value.code == "rate_required"


def test_first_rate_only_by_owner(tmp_path):
    from conftest import World

    world = World(tmp_path / "s.db", rate=None)
    with pytest.raises(DomainError) as e:
        world.shop.confirm_rate(world.seller)
    assert e.value.code == "rate_missing"


def test_rate_date_follows_shop_timezone(world):
    world.clock.t += 11 * 3600 + 30 * 60  # 23:30 в Ташкенте
    assert world.shop.today() == "2026-03-10"
    world.clock.t += 3600
    assert world.shop.today() == "2026-03-11"


def test_report_and_missed_close(world):
    pid = world.product(price=200, cost=100)
    sale = world.sell([(pid, 2000)])
    world.refund(sale, {0: 1000})
    report = reports.period(world.shop, "day")
    assert report["methods"]["cash_uzs"] == 52000 and report["returns"]["cash_uzs"] == 26000
    assert report["revenue_usd"] == 200 and report["profit_usd"] == 100
    assert report["profit_uzs"] == 26000 - 12800
    assert report["top"][0]["qty"] == 1000 and report["top"][0]["uzs"] == 26000
    assert reports.close_missed(world.shop) == 0  # сегодняшний день не закрываем сам
    world.clock.days(2)
    assert reports.close_missed(world.shop) == 1
    assert reports.close_missed(world.shop) == 0
    assert [c["day"] for c in reports.unsent(world.shop)] == ["2026-03-10"]


def test_close_again_after_new_sales(world):
    pid = world.product()
    close = lambda: world.op(world.owner, "close", {}, lambda c: reports.close_day(
        world.shop, c, world.owner["id"], world.shop.today()))
    world.sell([(pid, 1000)])
    close()
    world.sell([(pid, 1000)])
    close()
    assert [c["report"]["sales_count"] for c in reports.unsent(world.shop)] == [1, 2]
    world.sell([(pid, 1000)])
    world.clock.days(1)
    assert reports.close_missed(world.shop) == 1  # продажа после последнего закрытия
