from __future__ import annotations

import configparser
from pathlib import Path

from .core import ROOT, load_app_config

SUPPORTED = ("en-US", "zh-CN")
DEFAULT_LANGUAGE = "en-US"


def current_language() -> str:
    value = str(load_app_config().get("language") or DEFAULT_LANGUAGE).strip()
    return value if value in SUPPORTED else DEFAULT_LANGUAGE


def _unescape(value: str) -> str:
    return (value.replace("\\n", "\n")
                 .replace("\\r", "\r")
                 .replace("\\\\", "\\"))


def _read_catalog() -> dict[str, dict[str, str]]:
    path = ROOT / "config" / "i18n.ini"
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    if not path.is_file():
        return {}
    parser.read(path, encoding="utf-8")
    return {
        section: {key: _unescape(value) for key, value in parser.items(section)}
        for section in parser.sections()
    }


def entries(language: str | None = None) -> list[dict]:
    lang = language if language in SUPPORTED else current_language()
    catalog = _read_catalog()
    source = catalog.get("zh-CN", {})
    target = catalog.get(lang, source)
    return [
        {"id": key, "source": value, "target": target.get(key) or value}
        for key, value in source.items()
    ]


def languages() -> list[str]:
    return list(SUPPORTED)
