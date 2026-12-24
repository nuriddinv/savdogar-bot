import json
import threading
from pathlib import Path

import pytest

from app import money, stock
from app.errors import DomainError

VECTORS = json.loads((Path(__file__).parent / "vectors.json").read_text())


def code(exc_info):
    return exc_info.value.code


@pytest.mark.parametrize("case", VECTORS)
def test_totals_match_shared_vectors(case):
    weight = sum(money.line_weight(case["mode"], l["price"], l["price_uzs"], l["qty"], case["rate"])
                 for l in case["lines"])
    assert money.total_uzs(weight, case["step"]) == case["uzs"]
    assert (money.total_usd(weight, case["rate"]) if case["mode"] == "usd" else 0) == case["usd"]


def test_total_rounds_up_once_not_per_line(world):
    a = world.product("A", price=1, cost=0)
    b = world.product("B", price=1, cost=0)
    sale = world.sell([(a, 1000), (b, 1000)])  # 2 цента = 256 сум -> 1000, а не 1000 + 1000
    assert sale["total_uzs"] == 1000 and sale["total_usd"] == 2


def test_usd_cash_is_not_rounded(world):
    pid = world.product(price=99, cost=50)
    sale = world.sell([(pid, 1000)], "cash_usd")
    assert sale["paid"] == 99 and sale["total_uzs"] == 13000


def test_discount_takes_entered_sum(world):
    pid = world.product(price=200, cost=100)
    sale = world.sell([(pid, 2000, 20000)])
    assert sale["total_uzs"] == 40000
    assert sale["items"][0]["price"] == 156 and sale["items"][0]["price_uzs"] == 20000


def test_uzs_mode_needs_no_rate_and_refuses_dollars(uzs):
    pid = uzs.product(price=12000, cost=8000, unit="kg", qty=5000)
    assert uzs.sell([(pid, 1500)])["total_uzs"] == 18000
    with pytest.raises(DomainError) as e:
        uzs.sell([(pid, 1000)], "cash_usd", expected=0)
    assert code(e) == "bad_method"


def test_fifo_across_batches(world):
    pid = world.product(price=500, cost=100, qty=2000)
    world.receipt(pid, 3000, 150)
    world.receipt(pid, 5000, 300)
    sale = world.sell([(pid, 6000)])
    assert world.scalar("SELECT cost_milli FROM sales WHERE id=?", sale["sale_id"]) == (
        2000 * 100 + 3000 * 150 + 1000 * 300)
    assert world.stock(pid) == 4000


def test_below_cost_uses_fifo_and_rolls_back(world):
    pid = world.product(price=200, cost=100, qty=1000)
    world.receipt(pid, 1000, 190)
    with pytest.raises(DomainError) as e:  # две штуки: себестоимость 290 центов = 37120 сум
        world.sell([(pid, 2000, 18000)])
    assert code(e) == "below_cost" and set(e.value.extra) == {"product_id"}
    assert world.stock(pid) == 2000 and world.scalar("SELECT COUNT(*) FROM sales") == 0
    world.sell([(pid, 2000, 18560)])  # ровно в себестоимость можно
    assert world.stock(pid) == 0


def test_no_stock_and_negative_switch(world):
    pid = world.product(price=300, cost=100, qty=1000)
    with pytest.raises(DomainError) as e:
        world.sell([(pid, 2000)])
    assert code(e) == "no_stock" and e.value.extra["stock"] == 1000
    world.shop.save_settings(1000, True)
    sale = world.sell([(pid, 3000)])
    assert world.stock(pid) == -2000
    old_cost = world.scalar("SELECT cost_milli FROM sales WHERE id=?", sale["sale_id"])
    assert old_cost == 3000 * 100
    world.receipt(pid, 5000, 250)  # приход сначала закрывает недостачу
    assert world.stock(pid) == 3000
    assert world.scalar("SELECT qty_left FROM batches ORDER BY id DESC LIMIT 1") == 3000
    assert world.scalar("SELECT cost_milli FROM sales WHERE id=?", sale["sale_id"]) == old_cost
    world.refund(sale, {0: 3000})
    assert world.stock(pid) == 6000


def test_return_of_open_shortage(world):
    pid = world.product(price=300, cost=100, qty=1000)
    world.shop.save_settings(1000, True)
    sale = world.sell([(pid, 3000)])
    world.refund(sale, {0: 1000})
    assert world.stock(pid) == -1000
    world.refund(sale, {0: 2000})
    assert world.stock(pid) == 1000
    assert world.scalar("SELECT SUM(qty_left) FROM batches") == 1000


def test_concurrent_sale_of_last_unit(world):
    pid = world.product(qty=1000)
    body = world.body([(pid, 1000)])
    results, barrier = [], threading.Barrier(8)

    def attempt(n):
        from app import sales

        barrier.wait()
        try:
            world.shop.operation(world.owner["id"], "sale", f"race-{n:08d}", body,
                                 lambda c: sales.sell(world.shop, c, world.owner, body))
            results.append("ok")
        except DomainError as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=attempt, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["no_stock"] * 7 + ["ok"]
    assert world.stock(pid) == 0 and world.scalar("SELECT COUNT(*) FROM sales") == 1


def test_same_op_id_never_repeats(world):
    pid = world.product()
    body = world.body([(pid, 1000)])
    from app import sales

    run = lambda b: world.shop.operation(
        world.owner["id"], "sale", "same-op-id-1", b, lambda c: sales.sell(world.shop, c, world.owner, b))
    first, second = run(body), run(body)
    assert second["duplicate"] and second["sale_id"] == first["sale_id"] and world.stock(pid) == 9000
    with pytest.raises(DomainError) as e:
        run({**body, "method": "card"})
    assert code(e) == "op_conflict"
    world.clock.days(1)  # повтор после смены дня отдаёт прежний чек, а не просит курс
    assert run(body)["sale_id"] == first["sale_id"]


def test_inventory_and_writeoff(world):
    pid = world.product(qty=5000, cost=100)
    world.receipt(pid, 1000, 170)

    def inv(counted):
        lines = [{"product_id": pid, "counted": counted}]
        return world.op(world.owner, "inventory", {"lines": lines},
                        lambda c: stock.inventory(world.shop, c, world.owner["id"], lines))

    inv(8000)
    assert world.scalar("SELECT unit_cost FROM batches ORDER BY id DESC LIMIT 1") == 170
    inv(500 * 2)
    assert world.stock(pid) == 1000
    lines = [{"product_id": pid, "qty": 2000}]
    with pytest.raises(DomainError) as e:
        world.op(world.owner, "writeoff", {"lines": lines},
                 lambda c: stock.writeoff(world.shop, c, world.owner["id"], lines, ""))
    assert code(e) == "no_stock" and world.stock(pid) == 1000


def test_pcs_quantity_must_be_whole(world):
    pid = world.product()
    with pytest.raises(DomainError) as e:
        world.sell([(pid, 1500)])
    assert code(e) == "bad_qty"


def test_mode_locked_after_products(world):
    world.shop.set_mode("uzs")  # товаров ещё нет
    world.product()
    with pytest.raises(DomainError) as e:
        world.shop.set_mode("usd")
    assert code(e) == "mode_locked"


def test_stale_total_is_refused(world):
    pid = world.product()
    with pytest.raises(DomainError) as e:
        world.sell([(pid, 1000)], expected=1)
    assert code(e) == "total_changed" and world.stock(pid) == 10_000


def test_absurd_receipt_is_refused_not_crashing(world):
    pid = world.product()
    with pytest.raises(DomainError) as e:
        world.receipt(pid, money.MAX_QTY, money.MAX_PRICE)
    assert code(e) == "too_big" and world.stock(pid) == 10_000
