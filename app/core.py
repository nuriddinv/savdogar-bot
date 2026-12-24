"""Магазин: настройки, идемпотентность, пользователи, курс дня."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, money
from .errors import DomainError

INVITE_TTL = 24 * 3600
LANGS = ("uz-Cyrl", "uz-Latn", "ru")
MODES = ("usd", "uzs")
ROUND_STEPS = (1, 100, 500, 1000, 5000, 10000)
SELLER_DISCOUNT = 10      # процентов от цены товара, если владелец не задал другое
REFUSALS_LIMIT = 10       # отказов «ниже себестоимости» за день, после которых скидки продавцу закрыты
KEEP_OPS = 30 * 86400     # сколько помнить выполненные операции


class Shop:
    def __init__(self, path: Path | str, tz: str = "Asia/Tashkent", owner_id: int | None = None, clock=time.time,
                 owner_code: str = ""):
        self.path = Path(path)
        self.tz = ZoneInfo(tz)
        self.owner_id = owner_id
        self.owner_code = owner_code  # пусто только в режиме разработки и тестах
        self.clock = clock
        db.init(self.path)

    # ---- время
    def now(self) -> int:
        return int(self.clock())

    def today(self) -> str:
        return datetime.fromtimestamp(self.clock(), self.tz).date().isoformat()

    def local(self, ts: int) -> str:
        return datetime.fromtimestamp(ts, self.tz).strftime("%Y-%m-%d %H:%M")

    def session(self):
        return db.session(self.path)

    def tx(self):
        return db.tx(self.path)

    # ---- настройки
    def config(self, con) -> dict:
        raw = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM meta")}
        return {
            "mode": raw.get("mode"),
            "round_step": int(raw.get("round_step", "1000")),
            "allow_negative": raw.get("allow_negative", "0") == "1",
            "seller_discount": int(raw.get("seller_discount", SELLER_DISCOUNT)),
        }

    def require_mode(self, con) -> dict:
        cfg = self.config(con)
        if cfg["mode"] not in MODES:
            raise DomainError("setup_required")
        return cfg

    def _set(self, con, key: str, value: str) -> None:
        con.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise DomainError("bad_request", 400)
        with self.tx() as con:
            current = self.config(con)["mode"]
            if current == mode:
                return
            if current and con.execute("SELECT 1 FROM products LIMIT 1").fetchone():
                raise DomainError("mode_locked")
            self._set(con, "mode", mode)

    def save_settings(self, round_step: int, allow_negative: bool, seller_discount: int = SELLER_DISCOUNT) -> None:
        if round_step not in ROUND_STEPS or not 0 <= seller_discount <= 100:
            raise DomainError("bad_request", 400)
        with self.tx() as con:
            self._set(con, "round_step", str(round_step))
            self._set(con, "allow_negative", "1" if allow_negative else "0")
            self._set(con, "seller_discount", str(seller_discount))

    # ---- идемпотентность
    def operation(self, user_id: int, kind: str, op_id: str, body: dict, action):
        """action(con) выполняется ровно один раз на op_id, всё в одной транзакции."""
        digest = hashlib.sha256(
            json.dumps([kind, body], sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
        with self.tx() as con:
            row = con.execute("SELECT * FROM ops WHERE op_id=?", (op_id,)).fetchone()
            if row:
                if row["hash"] != digest or row["user_id"] != user_id or row["kind"] != kind:
                    raise DomainError("op_conflict")
                return {**json.loads(row["result"]), "duplicate": True}
            result = action(con)
            con.execute(
                "INSERT INTO ops VALUES(?,?,?,?,?,?)",
                (op_id, user_id, kind, digest, json.dumps(result, ensure_ascii=False), self.now()),
            )
            return result

    def cleanup(self) -> None:
        """Раз в день: удалить старые служебные записи, чтобы диск не рос."""
        old = self.now() - KEEP_OPS
        with self.tx() as con:
            con.execute("DELETE FROM ops WHERE created_at<?", (old,))
            con.execute("DELETE FROM refusals WHERE created_at<?", (old,))

    # ---- отказы «ниже себестоимости»: по ним продавец мог бы подбирать себестоимость
    def refusals(self, con, user_id: int) -> int:
        return con.execute(
            "SELECT COUNT(*) FROM refusals WHERE user_id=? AND day=?", (user_id, self.today())
        ).fetchone()[0]

    def note_refusal(self, user_id: int, product_id: int) -> int:
        """Записать отказ отдельной транзакцией (сама продажа отменена). -> сколько их сегодня."""
        with self.tx() as con:
            con.execute("INSERT INTO refusals(user_id, product_id, day, created_at) VALUES(?,?,?,?)",
                        (user_id, product_id, self.today(), self.now()))
            return self.refusals(con, user_id)

    # ---- пользователи
    def user(self, user_id: int) -> dict | None:
        with self.session() as con:
            row = con.execute("SELECT * FROM users WHERE id=? AND active=1", (user_id,)).fetchone()
            return dict(row) if row else None

    def owner(self) -> dict | None:
        with self.session() as con:
            row = con.execute("SELECT * FROM users WHERE role='owner' AND active=1").fetchone()
            return dict(row) if row else None

    def start(self, user_id: int, name: str, invite: str | None = None, code: str = "") -> str:
        """-> 'owner' | 'seller' (уже есть или только что добавлен) | 'denied' | 'bad_invite' | 'need_code'."""
        name = (name or "").strip()[:64] or str(user_id)
        with self.tx() as con:
            row = con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            owner = con.execute("SELECT id FROM users WHERE role='owner' AND active=1").fetchone()
            if self.owner_id:
                claims = user_id == self.owner_id
            else:
                claims = owner is None and hmac.compare_digest(code.encode(), self.owner_code.encode())
            if claims and (not owner or owner["id"] != user_id):
                con.execute("UPDATE users SET role='seller', active=0 WHERE role='owner'")
                con.execute(
                    "INSERT INTO users(id, role, name, created_at) VALUES(?,'owner',?,?) "
                    "ON CONFLICT(id) DO UPDATE SET role='owner', active=1, name=excluded.name",
                    (user_id, name, self.now()),
                )
                return "owner"
            if row and row["active"]:
                return row["role"]
            if invite:
                digest = hashlib.sha256(invite.encode()).hexdigest()
                used = con.execute(
                    "UPDATE invites SET used_by=? WHERE token_hash=? AND used_by IS NULL AND expires_at>?",
                    (user_id, digest, self.now()),
                ).rowcount
                if not used:
                    return "bad_invite"
                con.execute(
                    "INSERT INTO users(id, role, name, created_at) VALUES(?,'seller',?,?) "
                    "ON CONFLICT(id) DO UPDATE SET active=1, name=excluded.name",
                    (user_id, name, self.now()),
                )
                return "seller"
            return "need_code" if owner is None and not self.owner_id else "denied"

    def invite(self, owner_id: int) -> str:
        token = secrets.token_urlsafe(24)
        with self.tx() as con:
            con.execute("DELETE FROM invites WHERE expires_at<=?", (self.now(),))
            con.execute(
                "INSERT INTO invites(token_hash, created_by, expires_at) VALUES(?,?,?)",
                (hashlib.sha256(token.encode()).hexdigest(), owner_id, self.now() + INVITE_TTL),
            )
        return token

    def sellers(self) -> list[dict]:
        with self.session() as con:
            return [
                {"id": r["id"], "name": r["name"], "active": bool(r["active"])}
                for r in con.execute("SELECT * FROM users WHERE role='seller' ORDER BY active DESC, name")
            ]

    def set_seller_active(self, user_id: int, active: bool) -> None:
        with self.tx() as con:
            done = con.execute(
                "UPDATE users SET active=? WHERE id=? AND role='seller'", (int(active), user_id)
            ).rowcount
            if not done:
                raise DomainError("not_found")
            if not active:  # иначе старая неиспользованная ссылка вернула бы доступ
                con.execute("DELETE FROM invites WHERE used_by IS NULL")

    def set_lang(self, user_id: int, lang: str) -> None:
        if lang not in LANGS:
            raise DomainError("bad_request", 400)
        with self.tx() as con:
            con.execute("UPDATE users SET lang=? WHERE id=?", (lang, user_id))

    # ---- курс
    def rate_state(self, con) -> dict:
        today = self.today()
        row = con.execute("SELECT rate FROM rates WHERE day=?", (today,)).fetchone()
        last = con.execute("SELECT day, rate FROM rates WHERE day<? ORDER BY day DESC LIMIT 1", (today,)).fetchone()
        return {
            "today": row["rate"] if row else None,
            "last": last["rate"] if last else None,
            "last_day": last["day"] if last else None,
        }

    def current_rate(self, con, seen: int | None) -> int:
        """Курс дня для денежной операции; seen — курс, который видел клиент."""
        row = con.execute("SELECT rate FROM rates WHERE day=?", (self.today(),)).fetchone()
        if not row:
            raise DomainError("rate_required")
        if seen != row["rate"]:
            raise DomainError("rate_changed", rate=row["rate"])
        return row["rate"]

    def _write_rate(self, con, rate: int, user_id: int) -> None:
        con.execute(
            "INSERT INTO rates VALUES(?,?,?,?) ON CONFLICT(day) DO UPDATE SET "
            "rate=excluded.rate, set_by=excluded.set_by, set_at=excluded.set_at",
            (self.today(), rate, user_id, self.now()),
        )

    def set_rate(self, user: dict, rate: int) -> int:
        if user["role"] != "owner":
            raise DomainError("forbidden", 403)
        if not 1 <= rate <= money.MAX_RATE:
            raise DomainError("bad_request", 400)
        with self.tx() as con:
            if self.require_mode(con)["mode"] != "usd":
                raise DomainError("bad_request", 400)
            self._write_rate(con, rate, user["id"])
        return rate

    def confirm_rate(self, user: dict) -> tuple[int, bool]:
        """Оставить прошлый курс. -> (курс, только_что_подтверждён)."""
        with self.tx() as con:
            if self.require_mode(con)["mode"] != "usd":
                raise DomainError("bad_request", 400)
            state = self.rate_state(con)
            if state["today"]:
                return state["today"], False
            if not state["last"]:
                raise DomainError("rate_missing")
            self._write_rate(con, state["last"], user["id"])
            return state["last"], True

    # ---- обновления Telegram
    def claim_update(self, update_id: int) -> bool:
        with self.tx() as con:
            con.execute("DELETE FROM updates WHERE at<?", (self.now() - 7 * 86400,))
            return con.execute("INSERT OR IGNORE INTO updates VALUES(?,?)", (update_id, self.now())).rowcount == 1
