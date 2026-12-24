"""Целочисленная арифметика денег. Никаких float.

Базовая валюта магазина: центы (режим usd) или сумы (режим uzs).
Количество: тысячные доли единицы (1 шт = 1000).
«Вес» строки: точная сумма строки в 1/100000 сума, поэтому итог округляется один раз.
"""
from __future__ import annotations

QTY = 1000            # тысячных в одной единице
UNITS = 100_000       # единиц «веса» в одном суме
MAX_PRICE = 10**11
MAX_QTY = 10**9
MAX_RATE = 10**7
MAX_TOTAL_UZS = 10**13  # при таком пределе «вес» помещается в int64


def div_half_up(a: int, b: int) -> int:
    return (2 * a + b) // (2 * b)


def ceil_to(a: int, b: int, step: int) -> int:
    """a/b, округлённое вверх до кратного step."""
    d = b * step
    return -(-a // d) * step


def line_weight(mode: str, price: int, price_uzs: int | None, qty: int, rate: int | None) -> int:
    if price_uzs is not None:
        return price_uzs * qty * 100
    if mode == "usd":
        return price * rate * qty
    return price * qty * 100


def unit_price_from_uzs(mode: str, price_uzs: int, rate: int | None) -> int:
    return div_half_up(price_uzs * 100, rate) if mode == "usd" else price_uzs


def total_uzs(weight: int, step: int) -> int:
    return ceil_to(weight, UNITS, step)


def total_usd(weight: int, rate: int) -> int:
    """Центы, без округления до шага сумов."""
    return div_half_up(weight, rate * QTY)


def min_discounted_uzs(mode: str, price: int, rate: int | None, percent: int) -> int:
    """Наименьшая цена единицы в сумах при скидке percent от цены товара (дробная часть отбрасывается)."""
    return price * (rate if mode == "usd" else 100) * (100 - percent) // 10_000


def discount_uzs(mode: str, price: int, rate: int | None, qty: int, weight: int) -> int:
    """На сколько сумов строка дешевле, чем по цене товара."""
    return max(0, div_half_up(line_weight(mode, price, None, qty, rate) - weight, UNITS))


def covers_cost(mode: str, weight: int, cost_milli: int, rate: int | None) -> bool:
    """Сумма строки не ниже себестоимости. cost_milli: базовые единицы * 1000."""
    return weight >= cost_milli * (rate if mode == "usd" else 100)


def is_usd(method: str, mode: str) -> bool:
    return method == "cash_usd" or (method == "debt" and mode == "usd")


def paid_amount(method: str, mode: str, t_uzs: int, t_usd: int) -> int:
    """Сумма чека в валюте оплаты (долг хранится в базовой валюте)."""
    return t_usd if is_usd(method, mode) else t_uzs
