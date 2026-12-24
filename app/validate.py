"""Строгая проверка тела запроса: лишние поля, чужие типы и пропуски — bad_request."""
from __future__ import annotations

import re

from .errors import DomainError

OP_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")


def fail():
    raise DomainError("bad_request", 400)


def integer(lo: int = 0, hi: int = 10**13):
    def check(v):
        if type(v) is not int or not lo <= v <= hi:
            fail()
        return v
    return check


def string(limit: int = 200):
    def check(v):
        if type(v) is not str or len(v) > limit or "\x00" in v:
            fail()
        try:
            v.encode()
        except UnicodeEncodeError:
            fail()
        return v
    return check


def boolean(v):
    if type(v) is not bool:
        fail()
    return v


def op_id(v):
    if type(v) is not str or not OP_ID.fullmatch(v):
        fail()
    return v


def optional(inner):
    def check(v):
        return None if v is None else inner(v)
    check.optional = True
    return check


def obj(spec: dict):
    def check(v):
        if type(v) is not dict or set(v) - set(spec):
            fail()
        out = {}
        for key, rule in spec.items():
            if key not in v and not getattr(rule, "optional", False):
                fail()
            out[key] = rule(v.get(key))
        return out
    return check


def id_list(v):
    if type(v) is not list or not 1 <= len(v) <= 200:
        fail()
    return [integer(1)(x) for x in v]


def items(spec: dict, limit: int = 200):
    one = obj(spec)

    def check(v):
        if type(v) is not list or not 1 <= len(v) <= limit:
            fail()
        return [one(x) for x in v]
    return check
