import re
from pathlib import Path

from app.config import MESSAGES
from app.core import LANGS

ROOT = Path(__file__).resolve().parent.parent


def placeholders(text):
    return sorted(re.findall(r"\{(\w+)\}", text))


def test_bot_messages_complete():
    for key, values in MESSAGES.items():
        assert len(values) == len(LANGS) and all(values), key
        assert len({tuple(placeholders(v)) for v in values}) == 1, key


def test_every_server_error_has_app_text():
    source = "".join(p.read_text() for p in (ROOT / "app").glob("*.py"))
    codes = set(re.findall(r'DomainError\("(\w+)"', source)) | {"unauthorized", "expired", "internal"}
    dictionary = (ROOT / "webapp/js/i18n.js").read_text()
    missing = [c for c in codes if not re.search(rf"^  err_{c}:", dictionary, re.M)]
    assert not missing, missing


def test_no_ui_strings_outside_dictionaries():
    cyrillic = re.compile(r"[\"'`][^\"'`\n]*[ўқғҳЎҚҒҲ][^\"'`\n]*[\"'`]")
    for path in (ROOT / "webapp/js").rglob("*.js"):
        if path.name != "i18n.js":
            assert not cyrillic.search(path.read_text()), path
