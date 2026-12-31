"""Telegram-бот: вход, приглашения, копии, восстановление, Excel. Всё без parse_mode: текст не разбирается как разметка."""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
import tempfile
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo,
)

from . import backup, excel
from .config import Settings, t
from .core import LANGS, Shop
from .errors import DomainError
from .notify import Notifier

log = logging.getLogger("savdogar")

LANG_NAMES = {"uz-Cyrl": "Ўзбекча", "uz-Latn": "O‘zbekcha", "ru": "Русский"}
PENDING_TTL = 24 * 3600


def _keyboard(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=data) for text, data in row] for row in rows
    ])


def app_keyboard(base_url: str, lang: str) -> InlineKeyboardMarkup | None:
    if not base_url:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "open_app"), web_app=WebAppInfo(url=base_url + "/"))
    ]])


def _guess_lang(code: str | None) -> str:
    return "ru" if (code or "").startswith("ru") else "uz-Cyrl"


class Handlers:
    def __init__(self, shop: Shop, settings: Settings, notifier: Notifier):
        self.shop, self.settings, self.notifier = shop, settings, notifier
        self.pending = shop.path.parent / "pending"
        self.heavy = asyncio.Lock()  # файлы разбираем по одному: память на бесплатном хостинге мала

    def router(self) -> Router:
        router = Router()
        router.message.filter(F.chat.type == "private")
        router.message.register(self.start, CommandStart())
        router.message.register(self.lang, Command("lang"))
        router.message.register(self.backup, Command("backup"))
        router.message.register(self.export, Command("export"))
        router.message.register(self.document, F.document)
        router.message.register(self.other)
        router.callback_query.register(self.set_lang, F.data.startswith("lang:"))
        router.callback_query.register(self.restore, F.data.startswith("restore:"))
        router.callback_query.register(self.import_file, F.data.startswith("import:"))
        return router

    def _user(self, event) -> tuple[dict | None, str]:
        user = self.shop.user(event.from_user.id)
        return user, user["lang"] if user else _guess_lang(event.from_user.language_code)

    async def _owner(self, message: Message) -> dict | None:
        user, lang = self._user(message)
        if not user:
            await message.answer(t(lang, "denied"))
        elif user["role"] != "owner":
            await message.answer(t(lang, "owner_only"))
        else:
            return user
        return None

    async def start(self, message: Message, command: CommandObject) -> None:
        arg = command.args or ""
        invite = arg[4:] if arg.startswith("inv_") else None
        await self._enter(message, invite, "" if invite else arg.strip())

    async def _enter(self, message: Message, invite: str | None, code: str) -> None:
        outcome = self.shop.start(message.from_user.id, message.from_user.full_name, invite, code)
        user, lang = self._user(message)
        if not user:
            await message.answer(t(lang, outcome if outcome in ("bad_invite", "need_code") else "denied"))
            return
        await message.answer(
            t(lang, "welcome_owner" if user["role"] == "owner" else "welcome_seller"),
            reply_markup=app_keyboard(self.settings.base_url, lang),
        )

    async def other(self, message: Message) -> None:
        user, lang = self._user(message)
        if not user:  # код владельца можно прислать и обычным сообщением
            await self._enter(message, None, (message.text or "").strip()[:64])
            return
        await message.answer(
            t(lang, "help" if user["role"] == "owner" else "help_seller"),
            reply_markup=app_keyboard(self.settings.base_url, lang),
        )

    async def lang(self, message: Message) -> None:
        user, lang = self._user(message)
        if not user:
            await message.answer(t(lang, "denied"))
            return
        await message.answer(t(lang, "choose_lang"), reply_markup=_keyboard(
            [[(LANG_NAMES[code], f"lang:{code}")] for code in LANGS]))

    async def set_lang(self, query: CallbackQuery) -> None:
        user, lang = self._user(query)
        code = query.data.partition(":")[2]
        if not user or code not in LANGS:
            await query.answer(t(lang, "denied"), show_alert=True)
            return
        self.shop.set_lang(user["id"], code)
        await query.answer()
        await query.message.answer(t(code, "lang_saved"), reply_markup=app_keyboard(self.settings.base_url, code))

    async def backup(self, message: Message) -> None:
        user = await self._owner(message)
        if user:
            await self.notifier.backup(user)

    async def export(self, message: Message) -> None:
        user = await self._owner(message)
        if not user:
            return
        try:
            data = excel.export(self.shop, t(user["lang"], "export_headers").split("|"))
        except DomainError:
            await message.answer(t(user["lang"], "setup_first"))
            return
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "products.xlsx"
            path.write_bytes(data)
            await self.notifier.send_file(user["id"], path, f"savdogar-{self.shop.today()}.xlsx",
                                          t(user["lang"], "export_caption"))

    # ---- файлы: сначала проверка и подтверждение
    def _store(self, suffix: str) -> tuple[str, Path]:
        self.pending.mkdir(parents=True, exist_ok=True)
        for old in self.pending.iterdir():
            if self.shop.now() - old.stat().st_mtime > PENDING_TTL:
                old.unlink()
        key = secrets.token_hex(8)
        return key, self.pending / (key + suffix)

    async def document(self, message: Message, bot: Bot) -> None:
        user = await self._owner(message)
        if not user:
            return
        lang, doc = user["lang"], message.document
        name = (doc.file_name or "").lower()
        suffix = ".db.gz" if name.endswith(".db.gz") else Path(name).suffix
        limit = {".db": backup.MAX_SIZE, ".db.gz": backup.MAX_SIZE, ".xlsx": excel.MAX_FILE}.get(suffix)
        if limit is None:
            await message.answer(t(lang, "unknown_file"))
            return
        if not doc.file_size or doc.file_size > limit:
            await message.answer(t(lang, "file_too_big"))
            return
        key, path = self._store(suffix)
        await bot.download(doc, destination=path)
        if suffix == ".db.gz":
            packed, path = path, path.with_name(key + ".db")
            try:
                async with self.heavy:
                    await asyncio.to_thread(backup.unpack, packed, path)
            except DomainError:
                path.unlink(missing_ok=True)
                await message.answer(t(lang, "bad_backup"))
                return
            finally:
                packed.unlink(missing_ok=True)
        if suffix != ".xlsx":
            await self._preview_restore(message, lang, key, path)
        else:
            await self._preview_import(message, lang, key, path)

    async def _preview_restore(self, message: Message, lang: str, key: str, path: Path) -> None:
        try:
            async with self.heavy:
                info = await asyncio.to_thread(backup.validate, path)
        except DomainError:
            path.unlink(missing_ok=True)
            await message.answer(t(lang, "bad_backup"))
            return
        await message.answer(t(lang, "restore_confirm", **info), reply_markup=_keyboard(
            [[(t(lang, "yes_restore"), f"restore:ok:{key}")], [(t(lang, "cancel"), f"restore:no:{key}")]]))

    async def _preview_import(self, message: Message, lang: str, key: str, path: Path) -> None:
        try:
            async with self.heavy:
                result = await asyncio.to_thread(excel.preview, self.shop, path.read_bytes())
        except DomainError as exc:
            path.unlink(missing_ok=True)
            await message.answer(t(lang, "setup_first" if exc.code == "setup_required" else "import_failed"))
            return
        errors = result["errors"]
        lines = [t(lang, "import_preview", new=result["new"], update=result["update"], errors=len(errors))]
        lines += [t(lang, "import_row", row=row, field=t(lang, f"f_{field}")) for row, field in errors[:20]]
        if errors or not result["rows"]:
            path.unlink(missing_ok=True)
            lines.append(t(lang, "import_fix"))
            await message.answer("\n".join(lines))
            return
        lines.append(t(lang, "import_note"))
        await message.answer("\n".join(lines), reply_markup=_keyboard(
            [[(t(lang, "yes_import"), f"import:ok:{key}")], [(t(lang, "cancel"), f"import:no:{key}")]]))

    async def _confirmed(self, query: CallbackQuery, suffix: str) -> tuple[dict, str, Path] | None:
        """Общая проверка кнопки подтверждения: владелец, файл на месте, не отмена."""
        user, lang = self._user(query)
        if not user or user["role"] != "owner":
            await query.answer(t(lang, "owner_only"), show_alert=True)
            return None
        _, action, key = (query.data.split(":") + ["", ""])[:3]
        path = self.pending / (key + suffix)
        await query.answer()
        if not re.fullmatch(r"[0-9a-f]{16}", key) or not path.exists():
            await query.message.answer(t(lang, "expired"))
            return None
        await query.message.edit_reply_markup(reply_markup=None)
        if action != "ok":
            path.unlink()
            await query.message.answer(t(lang, "cancelled"))
            return None
        return user, key, path

    async def restore(self, query: CallbackQuery) -> None:
        confirmed = await self._confirmed(query, ".db")
        if not confirmed:
            return
        user, _, path = confirmed
        try:
            backup.restore(self.shop, path, user)
        except DomainError:
            await query.message.answer(t(user["lang"], "bad_backup"))
            return
        finally:
            path.unlink(missing_ok=True)
        await query.message.answer(t(user["lang"], "restored"))

    async def import_file(self, query: CallbackQuery) -> None:
        confirmed = await self._confirmed(query, ".xlsx")
        if not confirmed:
            return
        user, key, path = confirmed
        try:
            async with self.heavy:
                result = await asyncio.to_thread(
                    excel.apply, self.shop, user["id"], f"import_{key}", path.read_bytes())
        except DomainError:
            await query.message.answer(t(user["lang"], "import_failed"))
            return
        finally:
            path.unlink(missing_ok=True)
        await query.message.answer(t(user["lang"], "import_done", new=result["new"], update=result["update"]))


def build_dispatcher(shop: Shop, settings: Settings, notifier: Notifier) -> Dispatcher:
    dispatcher = Dispatcher()
    dispatcher.include_router(Handlers(shop, settings, notifier).router())
    return dispatcher
