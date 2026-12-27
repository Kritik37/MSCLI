"""Правила проекта. Читаются из главной ветки, а не из папки задачи:
правка .mscli/policy.json в ветке задачи ничего не меняет, пока её не подписали."""

from __future__ import annotations

import copy
import json

from .util import Stop, show

PATH = ".mscli/policy.json"

DEFAULT = {
    "version": 1,
    "main": "main",
    "key": {},
    "checks": [],
    "setup": "",
    "timeout_sec": 1800,
    "protected": [".mscli/**", ".mcp.json", "AGENTS.md", "CLAUDE.md", ".claude/**", ".codex/**", ".agents/**",
                  ".github/**", "acceptance/**", "mscli", "mscli.cmd"],
    "tests": ["tests/**", "test/**", "**/tests/**", "**/test_*.*", "**/*_test.*", "**/*.test.*", "**/*.spec.*"],
    "docs": ["docs/**", "**/*.md", "**/*.txt"],
    "secret_files": [".env", ".env.*", "**/.env", "**/.env.*", "**/*.pem", "**/*.pfx", "**/id_rsa*",
                     "**/id_ed25519*", "**/secrets.*"],
    "not_secret": ["**/.env.example", "**/.env.sample", ".env.example", ".env.sample"],
    "limits": {"max_active": 3, "lease_minutes": 30, "estimate_max": 30, "lines": 400, "files": 15,
               "small_lines": 20, "small_files": 2,
               "code_lines": 0},
    "review": {
        "types": ["код", "рефакторинг"],
        "high_risk_reviews": 2,
        "max_rounds": 2,
        "reviewers": {
            "claude": "claude -p --allowedTools \"Read,Grep,Glob\"",
            "codex": "codex exec --sandbox read-only -",
        },
    },
    "mutation": {"count": 4, "min_killed": 0.5},
    "deny_commands": [],
    "other_branches": "stop",
}


class Policy:
    def __init__(self, data: dict):
        self.data = data
        d = copy.deepcopy(DEFAULT)
        for k, v in data.items():
            if isinstance(v, dict) and isinstance(d.get(k), dict) and k != "key":
                d[k].update(v)
            else:
                d[k] = v
        # Само ядро защищено всегда, даже если список в файле урезали.
        for must in (".mscli/**", "AGENTS.md"):
            if must not in d["protected"]:
                d["protected"].append(must)
        self._d = d

    def __getattr__(self, name):
        try:
            return self.__dict__["_d"][name]
        except KeyError:
            raise AttributeError(name) from None


def load(repo, ref: str) -> Policy:
    raw = show(repo, ref, PATH)
    if raw is None:
        raise Stop(f"в ветке {ref} нет {PATH}", "поставьте MSCLI в проект командой init")
    try:
        return Policy(json.loads(raw))
    except ValueError as e:
        raise Stop(f"{PATH} повреждён: {e}", "верните прошлую версию файла")
