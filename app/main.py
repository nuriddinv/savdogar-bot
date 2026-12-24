"""Один процесс: aiohttp (мини-апп, API, webhook) + aiogram."""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import sys
import traceback

from aiohttp import web

from . import api, reports
from .config import Settings, SettingsError, load_settings, t
from .core import Shop
from .notify import DevNotifier, Notifier

log = logging.getLogger("savdogar")

WEBHOOK_PATH = "/telegram/webhook"


def add_webhook(app: web.Application, shop: Shop, settings: Settings, bot, dispatcher) -> None:
    from aiogram.types import Update

    async def webhook(request: web.Request) -> web.Response:
        given = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(given.encode("utf-8", "surrogateescape"), settings.webhook_secret.encode()):
            return web.Response(status=401)
        try:
            update = Update.model_validate(await request.json(), context={"bot": bot})
        except Exception:
            return web.Response(status=400)
        if shop.claim_update(update.update_id):  # повторная доставка не выполняется дважды
            try:
                await dispatcher.feed_update(bot, update)
            except Exception as exc:  # без текста исключения: в адресе файла есть токен бота
                log.error("update %s: %s\n%s", update.update_id, type(exc).__name__,
                          "".join(traceback.format_tb(exc.__traceback__)))
        return web.Response()

    app.router.add_post(WEBHOOK_PATH, webhook)


async def _announce(app: web.Application, settings: Settings, bot, dispatcher) -> None:
    """Webhook и кнопка меню. drop_pending_updates не ставим: иначе потерялось бы сообщение, разбудившее сервис."""
    from aiogram.types import MenuButtonWebApp, WebAppInfo

    async def webhook():
        await bot.set_webhook(
            settings.base_url + WEBHOOK_PATH, secret_token=settings.webhook_secret,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )

    async def menu():
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
            text=t("uz-Cyrl", "menu_button"), web_app=WebAppInfo(url=settings.base_url + "/")))

    async def username():
        app[api.STATE]["bot_username"] = (await bot.get_me()).username or ""

    # шаги независимы: сбой одного не должен оставить бота без webhook
    left = {"webhook": webhook, "кнопка меню": menu, "имя бота": username}
    for attempt in range(1, 4):
        for name, step in list(left.items()):
            try:
                await step()
                del left[name]
            except Exception as exc:  # текст исключения не пишем: в нём может быть токен
                log.error("не удалось настроить: %s (попытка %s): %s. Проверьте BOT_TOKEN и адрес.",
                          name, attempt, type(exc).__name__)
        if not left:
            shop = app[api.SHOP]
            if not settings.owner_id and not shop.owner():  # код нужен один раз, после входа владельца не пишется
                log.warning("Владельца ещё нет. Откройте https://t.me/%s?start=%s или пришлите боту код: %s",
                            app[api.STATE]["bot_username"], settings.owner_code, settings.owner_code)
            log.info("бот @%s готов, webhook установлен", app[api.STATE]["bot_username"])
            return
        await asyncio.sleep(3 * attempt)


def build(settings: Settings) -> web.Application:
    # имя файла не менять: в нём данные уже установленных магазинов
    shop = Shop(settings.data_dir / "dokon.db", settings.tz, settings.owner_id, owner_code=settings.owner_code)
    bot = dispatcher = None
    if settings.dev:
        notifier = DevNotifier(shop)
    else:
        from aiogram import Bot

        from .bot import build_dispatcher

        bot = Bot(settings.token)
        notifier = Notifier(shop, bot)
        dispatcher = build_dispatcher(shop, settings, notifier)

    app = api.make_app(shop, settings, notifier)
    if bot:
        add_webhook(app, shop, settings, bot, dispatcher)

    async def lifecycle(app):
        async def startup_tasks():
            if bot:
                await _announce(app, settings, bot, dispatcher)
            shop.cleanup()
            reports.close_missed(shop)
            app[api.STATE]["missed"] = shop.today()
            await notifier.flush_closes()

        task = asyncio.create_task(startup_tasks())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if bot:
            await bot.session.close()
        with shop.session() as con:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    app.cleanup_ctx.append(lifecycle)
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    try:
        settings = load_settings(dict(os.environ))
        app = build(settings)
    except SettingsError as exc:
        log.error("%s", exc)
        sys.exit(1)
    except PermissionError:
        log.error("Нет прав на запись в DATA_DIR. Проверьте volume.")
        sys.exit(1)
    if settings.dev:
        log.warning("DEV_MODE: вход без Telegram, только localhost. http://127.0.0.1:%s/?dev=1.%s",
                    settings.port, settings.dev_key)
    web.run_app(app, host=settings.host, port=settings.port, access_log=None, print=None, shutdown_timeout=10)


if __name__ == "__main__":
    main()
