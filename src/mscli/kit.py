"""Набор инструментов: MCP и навык сразу для Claude Code, Codex и Antigravity."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from . import scan
from .util import git_ok, read_json, write, write_json

AGENTS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}
SKILLS = (".claude/skills/mscli/SKILL.md", ".agents/skills/mscli/SKILL.md")
_NAME = re.compile(r"[A-Za-z0-9_-]+\Z")


def catalog() -> dict:
    from .install import template
    return json.loads(template("kits.json"))


def home() -> Path:
    return Path(os.environ.get("MSCLI_HOME") or Path.home())


def remember(**values) -> None:
    """Ответы, которые не меняются от проекта к проекту."""
    f = home() / ".mscli" / "kit.json"
    write_json(f, {**(read_json(f) or {}), **values})


def remembered() -> dict:
    try:
        return read_json(home() / ".mscli" / "kit.json") or {}
    except ValueError:
        return {}


# --- MCP в самом проекте: второй компьютер получит их через git ---------------------

def server(tool: dict, windows: bool | None = None) -> dict:
    if tool.get("url"):
        return {"url": tool["url"]}
    if os.name == "nt" if windows is None else windows:
        return {"command": "cmd", "args": ["/c", "npx", *tool["npx"]]}  # npx на Windows это .cmd, напрямую не запускается
    return {"command": "npx", "args": list(tool["npx"])}


def toml_table(name: str, s: dict) -> str:
    out = [f"[mcp_servers.{name}]"]
    for key in ("url", "command", "args"):
        if key in s:
            out.append(f"{key} = {json.dumps(s[key], ensure_ascii=False)}")
    return "\n".join(out) + "\n"


def add_project(root: Path, names: list[str], windows: bool | None = None) -> tuple[list[str], list[str]]:
    """Вписать MCP в настройки проекта. Возвращает записанные файлы и те, что тронуть нельзя."""
    tools = catalog()["tools"]
    chosen = {n: server(tools[n], windows) for n in names}
    written, skipped = [], []

    def may(rel: str) -> bool:
        f = root / rel
        if f.exists() and not git_ok(root, "ls-files", "--error-unmatch", rel):
            skipped.append(rel)  # файл есть, но в git его не положили: возможно, там ключи
            return False
        return True

    for rel, view in ((".mcp.json", lambda s: {"type": "http", **s} if "url" in s else s),
                      (".agents/mcp_config.json", lambda s: {"serverUrl": s["url"]} if "url" in s else s)):
        if not chosen or not may(rel):
            continue
        try:
            data = read_json(root / rel) or {}
            have = data.setdefault("mcpServers", {})
        except (ValueError, AttributeError):
            skipped.append(rel)
            continue
        new = {n: view(s) for n, s in chosen.items() if n not in have}
        if new:
            have.update(new)
            write_json(root / rel, data)
            written.append(rel)
    rel = ".codex/config.toml"
    if chosen and may(rel):
        old = (root / rel).read_text("utf-8") if (root / rel).exists() else ""
        new = [toml_table(n, s) for n, s in chosen.items() if f"[mcp_servers.{n}]" not in old]
        if new:
            write(root / rel, (old.rstrip("\n") + "\n\n" if old.strip() else "") + "\n".join(new))
            written.append(rel)
    return written, skipped


def in_project(root: Path) -> list[str]:
    try:
        return sorted((read_json(root / ".mcp.json") or {}).get("mcpServers", {}))
    except (ValueError, AttributeError):
        return []


# --- MCP, которые уже стоят на этом компьютере ---------------------------------------

def _clean(raw: dict) -> dict:
    """Привести запись к одному виду. Значения ключей не читаем дальше отметки «есть ключ»."""
    s = {}
    url = raw.get("url") or raw.get("serverUrl")
    if url:
        s["url"] = str(url)
    elif raw.get("command"):
        s["command"], s["args"] = str(raw["command"]), [str(a) for a in raw.get("args", [])]
    text = " ".join([s.get("url", ""), s.get("command", ""), *s.get("args", [])])
    s["secret"] = bool(any(raw.get(k) for k in ("env", "headers", "http_headers", "env_http_headers", "bearer_token_env_var",
                                                "headersHelper", "oauth"))
                       or scan.secrets(text) or re.search(r"(key|token|secret|password)=", text, re.I))
    return s


def _agy_file() -> Path:
    return home() / ".gemini" / "config" / "mcp_config.json"


def installed() -> dict[str, dict[str, dict]]:
    """Какие MCP какой агент уже видит на этом компьютере."""
    out: dict[str, dict[str, dict]] = {a: {} for a in AGENTS}
    for agent, f in (("claude", home() / ".claude.json"), ("antigravity", _agy_file())):
        try:
            servers = (read_json(f) or {}).get("mcpServers") or {}
            out[agent] = {n: _clean(s) for n, s in servers.items() if isinstance(s, dict)}
        except (ValueError, OSError, AttributeError):
            pass
    try:
        import tomllib
        text = (home() / ".codex" / "config.toml").read_text("utf-8")
        servers = tomllib.loads(text).get("mcp_servers", {})
        out["codex"] = {n: _clean(s) for n, s in servers.items() if isinstance(s, dict)}
    except ImportError:  # Python 3.10: видим только имена
        names = re.findall(r"^\[mcp_servers\.\"?([\w-]+)\"?\]", _read(home() / ".codex" / "config.toml"), re.M)
        out["codex"] = {n: {"secret": True} for n in names}
    except (OSError, ValueError):
        pass
    return out


def _read(f: Path) -> str:
    try:
        return f.read_text("utf-8")
    except OSError:
        return ""


def find_agent(agent: str) -> str:
    """Путь к программе агента или пустая строка."""
    return shutil.which({"claude": "claude", "codex": "codex", "antigravity": "agy"}[agent]) or ""


def present() -> list[str]:
    here = [a for a in AGENTS if find_agent(a)]
    if "antigravity" not in here and (home() / ".gemini").is_dir():
        here.append("antigravity")
    return here


def gaps(have: dict | None = None, agents: list[str] | None = None) -> tuple[list[tuple[str, str, dict]], list[str]]:
    """Каких MCP кому не хватает. Второй список: с ключами, их человек подключает сам."""
    have, agents = have or installed(), present() if agents is None else agents
    every: dict[str, dict] = {}
    for servers in have.values():
        for name, s in servers.items():
            if name not in every or every[name]["secret"]:
                every[name] = s
    todo, by_hand = [], []
    for name, s in sorted(every.items()):
        missing = [a for a in agents if name not in have[a]]
        if not missing:
            continue
        if s["secret"] or not _NAME.match(name) or not (s.get("url") or s.get("command")):
            by_hand.append(f"{name}: нет у {', '.join(AGENTS[a] for a in missing)}")
        else:
            todo += [(a, name, s) for a in missing]
    return todo, by_hand


def share(agent: str, name: str, s: dict) -> str:
    """Подключить MCP ещё одному агенту его же командой. Пустая строка: получилось."""
    if agent == "antigravity":
        f = _agy_file()
        try:
            data = read_json(f) or {}
            servers = data.setdefault("mcpServers", {})
        except (ValueError, AttributeError):
            return f"не смог прочитать {f}"
        if f.exists():
            shutil.copy2(f, f.with_name(f.name + ".mscli-backup"))
        servers[name] = {"serverUrl": s["url"]} if s.get("url") else {"command": s["command"], "args": s["args"]}
        write_json(f, data)
        return ""
    exe = find_agent(agent)
    if agent == "claude":
        args = ["mcp", "add", "--scope", "user"]
        args += ["--transport", "http", name, s["url"]] if s.get("url") else [name, "--", s["command"], *s["args"]]
    else:
        args = ["mcp", "add", name] + (["--url", s["url"]] if s.get("url") else ["--", s["command"], *s["args"]])
    try:
        p = subprocess.run([exe, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return type(e).__name__
    return "" if p.returncode == 0 else scan.mask(p.stdout.decode("utf-8", "replace").strip()[-300:])
