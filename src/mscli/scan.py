"""Поиск секретов и файлов-двойников вида report_final_v3.py."""

from __future__ import annotations

import re

SECRETS = [
    ("закрытый ключ", r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"),
    ("токен GitHub", r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"),
    ("ключ OpenAI, Anthropic или OpenRouter", r"\bsk-(?:ant-|or-|proj-)?[A-Za-z0-9_\-]{24,}"),
    ("ключ AWS", r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    ("ключ Google", r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    ("токен Telegram", r"\b\d{8,10}:AA[A-Za-z0-9_\-]{32,}"),
    ("токен Slack", r"\bxox[abprs]-[A-Za-z0-9\-]{20,}"),
    ("ссылка VPN", r"\b(?:vless|vmess|trojan)://[^\s\"'<>]{12,}"),
    ("пароль в строке подключения", r"\b[a-z][a-z0-9+]{2,}://[^\s:/@\"']+:[^\s:/@\"'{}$<>]{4,}@"),
]
_SECRETS = [(name, re.compile(rx)) for name, rx in SECRETS]

_JUNK = re.compile(
    r"(?:[ _\-.](?:final|copy|old|new|backup|bak|edited|fixed|v\d+|копия|финал|старый|новый))+"
    r"(?:\s*\(\d+\))?(?=\.[^./]+\Z|\Z)|\s\(\d+\)(?=\.[^./]+\Z)|\.(?:bak|orig|rej)\Z", re.IGNORECASE)


def secrets(text: str) -> list[str]:
    return [name for name, rx in _SECRETS if rx.search(text)]


def mask(text: str) -> str:
    for _, rx in _SECRETS:
        text = rx.sub("***", text)
    return text


def junk_name(path: str) -> bool:
    return bool(_JUNK.search(path.replace("\\", "/").rsplit("/", 1)[-1]))
