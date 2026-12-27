"""Общие мелочи: git, пути, шаблоны путей, запись файлов."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from functools import lru_cache
from pathlib import Path


class Stop(Exception):
    """Пайплайн не пускает дальше. Текст видит человек или агент."""

    def __init__(self, what: str, fix: str = "", details: list[str] | None = None):
        super().__init__(what)
        self.what, self.fix, self.details = what, fix, list(details or [])

    def __str__(self) -> str:
        out = [f"СТОП: {self.what}"]
        out += [f"  - {d}" for d in self.details]
        if self.fix:
            out.append(f"Что сделать: {self.fix}")
        return "\n".join(out)


# Переменные, которые git выставляет своим хукам. Если их не убрать, команда git
# для другой папки задачи попадёт не в тот индекс.
_GIT_ENV = ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_PREFIX", "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_QUARANTINE_PATH")


def clean_env(**extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV}
    env.update(extra)
    return env


def git(cwd, *args: str, ok: bool = True, keep_env: bool = False, stdin: bytes | None = None) -> str:
    """Запустить git и вернуть вывод. ok=False: при ошибке вернуть пустую строку."""
    p = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=str(cwd), input=stdin,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env=dict(os.environ) if keep_env else clean_env())
    if p.returncode != 0:
        if not ok:
            return ""
        err = (p.stderr or p.stdout).decode("utf-8", "replace").strip()
        raise Stop(f"git {' '.join(args[:3])}: {err[-600:]}")
    return p.stdout.decode("utf-8", "replace")


def git_ok(cwd, *args: str) -> bool:
    return subprocess.run(["git", *args], cwd=str(cwd), stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, env=clean_env()).returncode == 0


def rev(cwd, ref: str) -> str:
    return git(cwd, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", ok=False).strip()


_FULL = re.compile(r"[0-9a-f]{40,64}\Z")
_SHOWN: dict = {}


def show(cwd, ref: str, path: str) -> str | None:
    """Содержимое файла в коммите или None, если файла там нет."""
    key = (str(cwd), ref, path)
    if key in _SHOWN:
        return _SHOWN[key]
    p = subprocess.run(["git", "cat-file", "blob", f"{ref}:{path}"], cwd=str(cwd), stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, env=clean_env())
    out = p.stdout.decode("utf-8", "replace") if p.returncode == 0 else None
    if _FULL.match(ref):  # коммит неизменен, ветка нет
        _SHOWN[key] = out
    return out


def norm(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def sha(text: str) -> str:
    return hashlib.sha256(norm(text).encode("utf-8")).hexdigest()


def canon(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(norm(text).encode("utf-8"))
    for i in range(40):  # на Windows файл может на миг держать другой процесс или антивирус
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if os.name != "nt" or i == 39:
                raise
            time.sleep(0.05)


def write_json(path: Path, obj) -> None:
    write(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return default


@lru_cache(maxsize=2048)
def _rx(pattern: str) -> re.Pattern:
    """Шаблон пути: * внутри папки, ** через папки, ? один знак."""
    p, out, i = pattern.replace("\\", "/").strip("/") if pattern != "/" else pattern, "", 0
    if pattern.endswith("/"):
        p += "/**"
    while i < len(p):
        if p.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif p.startswith("**", i):
            out += ".*"
            i += 2
        elif p[i] == "*":
            out += "[^/]*"
            i += 1
        elif p[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(p[i])
            i += 1
    return re.compile(out + r"\Z", re.IGNORECASE if os.name == "nt" else 0)


def match(path: str, patterns) -> bool:
    path = path.replace("\\", "/")
    return any(_rx(p).match(path) for p in patterns)


def _head(pattern: str) -> str:
    """Часть шаблона до первой звёздочки."""
    p = pattern.replace("\\", "/").strip("/")
    return re.split(r"[*?]", p, maxsplit=1)[0]


def overlap(a, b, files) -> list[str]:
    """Где пересекаются два набора шаблонов: по живым файлам и по самим шаблонам."""
    hits = [f for f in files if match(f, a) and match(f, b)]
    for x in a:
        for y in b:
            hx, hy = _head(x), _head(y)
            wild_x, wild_y = hx != x.replace("\\", "/").strip("/"), hy != y.replace("\\", "/").strip("/")
            if x == y or (not wild_x and match(x, [y])) or (not wild_y and match(y, [x])):
                hits.append(f"{x} и {y}")
            elif ("**" in x and hy.startswith(hx)) or ("**" in y and hx.startswith(hy)):
                hits.append(f"{x} и {y}")
    return sorted(set(hits))
