"""Сообщения и файлы владельцу."""
from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from pathlib import Path

from . import backup, reports
from .config import t
from .core import Shop

log = logging.getLogger("savdogar")

MESSAGE_LIMIT = 3500  # у Telegram 4096; запас на символы, которые он считает за два


def fmt_sum(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def fmt_usd(cents: int) -> str:
    sign, cents = ("-" if cents < 0 else ""), abs(cents)
    return f"{sign}${fmt_sum(cents // 100)}.{cents % 100:02d}"


def fmt_qty(milli: int) -> str:
    whole, frac = divmod(abs(milli), 1000)
    tail = f".{frac:03d}".rstrip("0") if frac else ""
    return ("-" if milli < 0 else "") + fmt_sum(whole) + tail


def format_report(report: dict, lang: str) -> str:
    usd = report["mode"] == "usd"
    som = lambda v: f"{fmt_sum(v)} {t(lang, 'sum')}"
    base = fmt_usd if usd else som
    m, r, p = report["methods"], report["returns"], report["payments"]
    lines = [
        t(lang, "rep_title", day=report["from"]),
        t(lang, "rep_count", n=report["sales_count"]),
        t(lang, "rep_cash_uzs", v=som(m["cash_uzs"])),
    ]
    if usd:
        lines.append(t(lang, "rep_cash_usd", v=fmt_usd(m["cash_usd"])))
    lines += [t(lang, "rep_card", v=som(m["card"])), t(lang, "rep_debt", v=base(m["debt"]))]
    lines.append(t(lang, "rep_returns", n=r["count"]))
    for kind, show in (("cash_uzs", som), ("cash_usd", fmt_usd), ("card", som), ("debt", base)):
        if r[kind]:
            lines.append(t(lang, "rep_returned", kind=t(lang, f"k_{kind}"), v=show(r[kind])))
    paid = som(p["uzs"]) + (f" + {fmt_usd(p['usd'])}" if usd and p["usd"] else "")
    lines.append(t(lang, "rep_paid_debt", v=paid))
    if usd:
        lines.append(t(lang, "rep_revenue", v=f"{fmt_usd(report['revenue_usd'])} / {som(report['revenue_uzs'])}"))
        lines.append(t(lang, "rep_profit", v=f"{fmt_usd(report['profit_usd'])} / {som(report['profit_uzs'])}"))
    else:
        lines.append(t(lang, "rep_revenue", v=som(report["revenue_uzs"])))
        lines.append(t(lang, "rep_profit", v=som(report["profit_uzs"])))
    if report.get("discounts_uzs"):
        lines.append(t(lang, "rep_discounts", v=som(report["discounts_uzs"])))
    if report.get("low"):
        lines += ["", t(lang, "rep_low")]
        lines += [f"• {p['name']}: {fmt_qty(p['stock'])} {t(lang, p['unit'])}" for p in report["low"]]
    return "\n".join(lines)


def split_text(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Длинный отчёт — несколькими сообщениями, по границам строк."""
    parts, current = [], ""
    for line in text.split("\n"):
        line = line[:limit]
        if current and len(current) + 1 + len(line) > limit:
            parts.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    return [*parts, current]


class Notifier:
    """Отправка через бота. Для тестов и dev-режима подменяются send_text / send_file."""

    def __init__(self, shop: Shop, bot=None):
        self.shop, self.bot = shop, bot
        self._lock = asyncio.Lock()
        self._copy_due = False  # отчёт ушёл, а копия базы ещё нет

    async def send_text(self, chat_id: int, text: str) -> None:
        await self.bot.send_message(chat_id, text)

    async def send_file(self, chat_id: int, path: Path, filename: str, caption: str) -> None:
        from aiogram.types import FSInputFile

        await self.bot.send_document(chat_id, FSInputFile(path, filename=filename), caption=caption)

    async def owner(self, key: str, **kw) -> None:
        owner = self.shop.owner()
        if not owner:
            return
        try:
            await self.send_text(owner["id"], t(owner["lang"], key, **kw))
        except Exception as exc:  # уведомление не должно ломать операцию
            log.warning("не удалось написать владельцу: %s", type(exc).__name__)

    async def backup(self, user: dict) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy = backup.pack(backup.make_copy(self.shop, Path(tmp) / "copy.db"))
            await self.send_file(
                user["id"], copy, f"savdogar-{self.shop.today()}{''.join(copy.suffixes)}",
                t(user["lang"], "backup_caption")
            )

    async def flush_closes(self) -> bool:
        """Отправить неотправленные отчёты закрытия дня и одну копию базы. False — отправить не удалось."""
        async with self._lock:
            owner = self.shop.owner()
            pending = reports.unsent(self.shop)
            if not owner or not (pending or self._copy_due):
                return not pending
            try:
                for item in pending:
                    for part in split_text(format_report(item["report"], owner["lang"])):
                        await self.send_text(owner["id"], part)
                    reports.mark_sent(self.shop, item["close_id"])  # сразу: сбой дальше не повторит этот отчёт
                    self._copy_due = True
                await self.backup(owner)
                self._copy_due = False
            except Exception as exc:  # повторим при следующем запуске или закрытии
                log.warning("отчёт не отправлен: %s", type(exc).__name__)
                return False
            return True


class DevNotifier(Notifier):
    async def send_text(self, chat_id: int, text: str) -> None:
        log.info("[dev] сообщение %s:\n%s", chat_id, text)

    async def send_file(self, chat_id: int, path: Path, filename: str, caption: str) -> None:
        outbox = self.shop.path.parent / "outbox"
        outbox.mkdir(exist_ok=True)
        shutil.copy(path, outbox / filename)
        log.info("[dev] файл для %s: %s", chat_id, outbox / filename)
