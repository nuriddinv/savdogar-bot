"""Настройки из переменных окружения и все тексты бота.

Тексты: (узбекский кириллица, узбекский латиница, русский). В логике строк нет.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from .core import LANGS

log = logging.getLogger("savdogar")


class SettingsError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    token: str
    owner_id: int | None
    tz: str
    data_dir: Path
    host: str
    port: int
    base_url: str
    webhook_secret: str
    dev: bool
    owner_code: str = ""
    dev_key: str = ""  # одноразовый ключ входа без Telegram, новый при каждом запуске


def load_settings(env: dict) -> Settings:
    get = lambda key: (env.get(key) or "").strip()
    dev = get("DEV_MODE") == "1"
    host = get("HOST") or ("127.0.0.1" if dev else "0.0.0.0")
    if dev:
        railway = sorted(k for k in env if k.startswith("RAILWAY_"))
        if railway:
            raise SettingsError(f"DEV_MODE=1 запрещён на Railway (есть {railway[0]}). Уберите DEV_MODE.")
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise SettingsError("DEV_MODE=1 работает только на localhost: уберите HOST.")
    token = get("BOT_TOKEN")
    if not dev and not re.fullmatch(r"\d+:[A-Za-z0-9_-]{30,}", token):
        raise SettingsError("Не задан или неверен BOT_TOKEN. Создайте бота в @BotFather и добавьте переменную BOT_TOKEN.")
    owner = get("OWNER_ID")
    if owner and not owner.isdigit():
        raise SettingsError("OWNER_ID должен быть числом (ваш Telegram ID).")
    code = "" if dev else get("OWNER_CODE")
    if code and not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", code):
        raise SettingsError("OWNER_CODE: нужно 12-64 символа A-Za-z0-9_-.")
    if not code and not dev:  # не меняется между запусками; виден в логах, пока владельца нет
        code = hmac.new(token.encode(), b"owner-code", hashlib.sha256).hexdigest()[:20]
    tz = get("TZ") or "Asia/Tashkent"
    try:
        ZoneInfo(tz)
    except Exception as exc:
        raise SettingsError(f"Неизвестный часовой пояс TZ={tz!r}.") from exc
    port = get("PORT") or "8080"
    if not port.isdigit():
        raise SettingsError("PORT должен быть числом.")
    base = ""
    if not dev:
        domain = get("RAILWAY_PUBLIC_DOMAIN")
        base = f"https://{domain}" if domain else get("PUBLIC_URL").rstrip("/")
        if not base.startswith("https://"):
            raise SettingsError(
                "Нет публичного адреса. На Railway сгенерируйте домен (Settings -> Networking), "
                "в другом месте задайте PUBLIC_URL=https://ваш-домен."
            )
    secret = get("WEBHOOK_SECRET")
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", secret):
        if secret:
            log.warning("WEBHOOK_SECRET не подходит (нужно 16-256 символов A-Za-z0-9_-), использую производный от токена")
        secret = hmac.new(token.encode(), b"webhook", hashlib.sha256).hexdigest()
    return Settings(
        token=token, owner_id=int(owner) if owner else None, tz=tz,
        data_dir=Path(get("DATA_DIR") or "data"), host=host, port=int(port), base_url=base,
        webhook_secret=secret, dev=dev, owner_code=code,
        dev_key=secrets.token_hex(8) if dev else "",
    )


# fmt: off
MESSAGES: dict[str, tuple[str, str, str]] = {
    "menu_button": ("Дўкон", "Do‘kon", "Магазин"),
    "open_app": ("Дўконни очиш", "Do‘konni ochish", "Открыть магазин"),
    "welcome_owner": (
        "Салом! Сиз дўкон эгасисиз. Қуйидаги тугма орқали дўконни очинг.",
        "Salom! Siz do‘kon egasisiz. Quyidagi tugma orqali do‘konni oching.",
        "Здравствуйте! Вы владелец магазина. Откройте магазин кнопкой ниже."),
    "welcome_seller": (
        "Салом! Сиз сотувчи сифатида қўшилдингиз.",
        "Salom! Siz sotuvchi sifatida qo‘shildingiz.",
        "Здравствуйте! Вы добавлены как продавец."),
    "denied": (
        "Рухсат йўқ. Дўкон эгасидан таклиф ҳаволасини сўранг.",
        "Ruxsat yo‘q. Do‘kon egasidan taklif havolasini so‘rang.",
        "Нет доступа. Попросите у владельца ссылку-приглашение."),
    "need_code": (
        "Дўкон эгаси ҳали белгиланмаган. Агар бот сизники бўлса, OWNER_CODE кодини шу ерга ёзинг. "
        "У серверингиз ўзгарувчиларида ёки логларида бор.",
        "Do‘kon egasi hali belgilanmagan. Agar bot sizniki bo‘lsa, OWNER_CODE kodini shu yerga yozing. "
        "U serveringiz o‘zgaruvchilarida yoki loglarida bor.",
        "Владелец магазина ещё не назначен. Если бот ваш, пришлите сюда код OWNER_CODE. "
        "Он есть в переменных или логах вашего сервера."),
    "bad_invite": (
        "Таклиф ҳаволаси эскирган ёки ишлатилган. Янгисини сўранг.",
        "Taklif havolasi eskirgan yoki ishlatilgan. Yangisini so‘rang.",
        "Приглашение истекло или уже использовано. Попросите новое."),
    "help": (
        "/start — дўконни очиш\n/lang — тил\n/backup — база нусхаси\n/export — маҳсулотлар Excel файлида\n\n"
        "Тиклаш учун .db нусхасини, импорт учун .xlsx файлини шу ерга юборинг.",
        "/start — do‘konni ochish\n/lang — til\n/backup — baza nusxasi\n/export — mahsulotlar Excel faylida\n\n"
        "Tiklash uchun .db nusxasini, import uchun .xlsx faylini shu yerga yuboring.",
        "/start — открыть магазин\n/lang — язык\n/backup — копия базы\n/export — товары в Excel\n\n"
        "Для восстановления пришлите копию .db, для импорта — файл .xlsx."),
    "help_seller": (
        "/start — дўконни очиш\n/lang — тил",
        "/start — do‘konni ochish\n/lang — til",
        "/start — открыть магазин\n/lang — язык"),
    "choose_lang": ("Тилни танланг", "Tilni tanlang", "Выберите язык"),
    "lang_saved": ("Тил сақланди", "Til saqlandi", "Язык сохранён"),
    "owner_only": ("Бу фақат дўкон эгаси учун", "Bu faqat do‘kon egasi uchun", "Это только для владельца"),
    "setup_first": ("Аввал дўконни очиб, нарх валютасини танланг.", "Avval do‘konni ochib, narx valyutasini tanlang.",
                    "Сначала откройте магазин и выберите валюту цен."),
    "unknown_file": ("Фақат .db (тиклаш) ёки .xlsx (импорт) файли қабул қилинади.",
                     "Faqat .db (tiklash) yoki .xlsx (import) fayli qabul qilinadi.",
                     "Принимаются только .db (восстановление) или .xlsx (импорт)."),
    "file_too_big": ("Файл жуда катта.", "Fayl juda katta.", "Файл слишком большой."),
    "yes_restore": ("Ҳа, тиклаш", "Ha, tiklash", "Да, восстановить"),
    "yes_import": ("Ҳа, юклаш", "Ha, yuklash", "Да, загрузить"),
    "cancel": ("Бекор қилиш", "Bekor qilish", "Отмена"),
    "cancelled": ("Бекор қилинди.", "Bekor qilindi.", "Отменено."),
    "expired": ("Бу сўров эскирган. Файлни қайта юборинг.", "Bu so‘rov eskirgan. Faylni qayta yuboring.",
                "Запрос устарел. Пришлите файл ещё раз."),
    "restore_confirm": (
        "Нусхада: маҳсулотлар — {products}, чеклар — {sales}, охирги сотув — {last_day}.\n"
        "Ҳозирги база шу нусха билан алмаштирилади. Тиклансинми?",
        "Nusxada: mahsulotlar — {products}, cheklar — {sales}, oxirgi sotuv — {last_day}.\n"
        "Hozirgi baza shu nusxa bilan almashtiriladi. Tiklansinmi?",
        "В копии: товаров — {products}, чеков — {sales}, последняя продажа — {last_day}.\n"
        "Текущая база будет заменена этой копией. Восстановить?"),
    "restored": (
        "База тикланди. Олдинги базанинг эҳтиёт нусхаси серверда сақланди.",
        "Baza tiklandi. Oldingi bazaning ehtiyot nusxasi serverda saqlandi.",
        "База восстановлена. Страховочная копия прежней базы сохранена на сервере."),
    "bad_backup": ("Бу файл дўкон нусхаси эмас ёки бузилган. База ўзгармади.",
                   "Bu fayl do‘kon nusxasi emas yoki buzilgan. Baza o‘zgarmadi.",
                   "Это не копия магазина или файл повреждён. База не изменена."),
    "import_preview": (
        "Янги маҳсулотлар: {new}\nЯнгиланадиган: {update}\nХато қаторлар: {errors}",
        "Yangi mahsulotlar: {new}\nYangilanadigan: {update}\nXato qatorlar: {errors}",
        "Новых товаров: {new}\nБудет обновлено: {update}\nСтрок с ошибками: {errors}"),
    "import_note": (
        "Мавжуд маҳсулотда қолдиқ ва таннарх ўзгармайди.",
        "Mavjud mahsulotda qoldiq va tannarx o‘zgarmaydi.",
        "У существующих товаров остаток и себестоимость не меняются."),
    "import_row": ("{row}-қатор: {field}", "{row}-qator: {field}", "Строка {row}: {field}"),
    "import_fix": ("Хатоларни тузатиб, файлни қайта юборинг.", "Xatolarni tuzatib, faylni qayta yuboring.",
                   "Исправьте ошибки и пришлите файл ещё раз."),
    "import_done": ("Юкланди. Янги: {new}, янгиланди: {update}.", "Yuklandi. Yangi: {new}, yangilandi: {update}.",
                    "Загружено. Новых: {new}, обновлено: {update}."),
    "import_failed": ("Файлни юклаб бўлмади. Қайта юборинг.", "Faylni yuklab bo‘lmadi. Qayta yuboring.",
                      "Не удалось загрузить файл. Пришлите его ещё раз."),
    "f_barcode": ("штрих-код", "shtrix-kod", "штрихкод"),
    "f_name": ("номи", "nomi", "название"),
    "f_unit": ("бирлик (pcs ёки kg)", "birlik (pcs yoki kg)", "единица (pcs или kg)"),
    "f_price": ("нарх", "narx", "цена"),
    "f_cost": ("таннарх", "tannarx", "себестоимость"),
    "f_stock": ("қолдиқ", "qoldiq", "остаток"),
    "f_min": ("минимал қолдиқ", "minimal qoldiq", "минимальный остаток"),
    "f_formula": ("формула мумкин эмас", "formula mumkin emas", "формулы запрещены"),
    "f_duplicate": ("такрорий маҳсулот", "takroriy mahsulot", "товар повторяется"),
    "export_headers": (
        "Штрих-код|Номи|Бирлик (pcs/kg)|Нарх|Таннарх|Қолдиқ|Минимал қолдиқ",
        "Shtrix-kod|Nomi|Birlik (pcs/kg)|Narx|Tannarx|Qoldiq|Minimal qoldiq",
        "Штрихкод|Название|Единица (pcs/kg)|Цена|Себестоимость|Остаток|Минимум"),
    "export_caption": ("Маҳсулотлар", "Mahsulotlar", "Товары"),
    "backup_caption": (
        "База нусхаси. Тиклаш учун шу файлни ботга юборинг.",
        "Baza nusxasi. Tiklash uchun shu faylni botga yuboring.",
        "Копия базы. Для восстановления отправьте этот файл боту."),
    "seller_rate": ("{name} бугунги курсни тасдиқлади: {rate} сўм.", "{name} bugungi kursni tasdiqladi: {rate} so‘m.",
                    "{name} подтвердил(а) курс на сегодня: {rate} сум."),
    "seller_waits_rate": (
        "{name} сотишни бошлай олмаяпти: курс киритилмаган.",
        "{name} sotishni boshlay olmayapti: kurs kiritilmagan.",
        "{name} не может начать продажи: курс не введён."),
    "seller_return": (
        "↩️ {name}: №{sale} чек бўйича қайтариш, {v}.",
        "↩️ {name}: №{sale} chek bo‘yicha qaytarish, {v}.",
        "↩️ {name}: возврат по чеку №{sale}, {v}."),
    "seller_probe": (
        "⚠️ {name} бугун {n} марта таннархдан паст нархда сотмоқчи бўлди. Таннархни билмоқчи бўлаётган бўлиши мумкин.",
        "⚠️ {name} bugun {n} marta tannarxdan past narxda sotmoqchi bo‘ldi. Tannarxni bilmoqchi bo‘layotgan bo‘lishi mumkin.",
        "⚠️ {name} сегодня {n} раз пытался(ась) продать ниже себестоимости. Возможно, подбирает себестоимость."),
    "rep_title": ("Кун ҳисоботи: {day}", "Kun hisoboti: {day}", "Отчёт за день: {day}"),
    "rep_count": ("Чеклар: {n}", "Cheklar: {n}", "Чеков: {n}"),
    "rep_cash_uzs": ("Нақд сўм: {v}", "Naqd so‘m: {v}", "Наличные сум: {v}"),
    "rep_cash_usd": ("Нақд $: {v}", "Naqd $: {v}", "Наличные $: {v}"),
    "rep_card": ("Карта: {v}", "Karta: {v}", "Карта: {v}"),
    "rep_debt": ("Қарзга: {v}", "Qarzga: {v}", "В долг: {v}"),
    "rep_returns": ("Қайтаришлар: {n}", "Qaytarishlar: {n}", "Возвратов: {n}"),
    "rep_returned": ("Қайтарилди — {kind}: {v}", "Qaytarildi — {kind}: {v}", "Возвращено — {kind}: {v}"),
    "rep_paid_debt": ("Қарз тўланди: {v}", "Qarz to‘landi: {v}", "Погашено долгов: {v}"),
    "rep_revenue": ("Тушум: {v}", "Tushum: {v}", "Выручка: {v}"),
    "rep_profit": ("Фойда: {v}", "Foyda: {v}", "Прибыль: {v}"),
    "rep_discounts": ("Чегирмалар: {v}", "Chegirmalar: {v}", "Скидки: {v}"),
    "rep_low": ("Тугаяпти:", "Tugayapti:", "Заканчиваются:"),
    "pcs": ("дона", "dona", "шт"),
    "kg": ("кг", "kg", "кг"),
    "k_cash_uzs": ("нақд сўм", "naqd so‘m", "наличные сум"),
    "k_cash_usd": ("нақд $", "naqd $", "наличные $"),
    "k_card": ("карта", "karta", "карта"),
    "k_debt": ("қарздан ечилди", "qarzdan yechildi", "списано с долга"),
    "sum": ("сўм", "so‘m", "сум"),
}
# fmt: on


def t(lang: str, key: str, **kw) -> str:
    text = MESSAGES[key][LANGS.index(lang) if lang in LANGS else 0]
    return text.format(**kw) if kw else text
