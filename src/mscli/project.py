"""Проект под управлением MSCLI: где что лежит, состояние карточек, подписи на главной ветке."""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import re
import sys
import time
from pathlib import Path

from . import policy as policy_mod
from . import sign
from .util import Stop, canon, git, git_ok, read_json, rev, sha, show, write_json

TASKS = "docs/tasks"
RELEASES = "docs/releases"
PASSPORT = "docs/PROJECT.md"
PLAN, WORK, READY, DONE, DROPPED, STUCK = "план", "работа", "сдана", "принята", "снята", "застряла"
ACTIVE = (PLAN, WORK, READY, STUCK)


def find_common_dir(start) -> Path | None:
    """Общая папка .git: одна на главную папку и на все папки задач."""
    out = git(start, "rev-parse", "--git-common-dir", ok=False).strip()
    return (Path(start) / out).resolve() if out else None


class Project:
    def __init__(self, start="."):
        common = find_common_dir(start)
        if not common:
            raise Stop("здесь нет проекта git", "перейдите в папку проекта или выполните init")
        self.common = common
        self.home = common / "mscli"
        self.config = read_json(self.home / "config.json")
        if not self.config:
            raise Stop("MSCLI не установлен на этом компьютере для этого проекта",
                       "в папке проекта: mscli install (если проект уже с MSCLI) или init (если ещё нет)")
        self.root = Path(self.config["root"])
        self.main = self.config["main"]
        self.key = self.config["key"]
        self._policy: tuple = ("", None)
        self._signed: dict[str, str] = {}

    # --- правила и главная ветка -------------------------------------------------

    @property
    def policy(self) -> policy_mod.Policy:
        at = self.main_sha
        if self._policy[0] != at:
            self._policy = (at, policy_mod.load(self.root, at))
        return self._policy[1]

    @property
    def main_ref(self) -> str:
        return f"refs/heads/{self.main}"

    @property
    def main_sha(self) -> str:
        return rev(self.root, self.main_ref)

    # --- карточки ----------------------------------------------------------------

    def worktree(self, tid: str) -> Path:
        return self.root / ".worktrees" / tid

    def branch(self, tid: str) -> str:
        return f"task/{tid}" if tid.startswith("T") else f"pack/{tid}"

    def folder(self, tid: str) -> Path:
        return self.worktree(tid) / TASKS / tid

    @contextlib.contextmanager
    def state(self):
        """Прочитать и изменить общее состояние под замком, чтобы два агента не столкнулись."""
        lock = self.home / "state.lock"
        until = time.time() + 20
        while True:
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except (FileExistsError, PermissionError):
                with contextlib.suppress(OSError):
                    if time.time() - lock.stat().st_mtime > 60:
                        lock.unlink()
                        continue
                if time.time() > until:
                    raise Stop("состояние занято другим процессом MSCLI", "повторите через минуту")
                time.sleep(0.05)
        try:
            data = self.read_state()
            before = canon(data)
            yield data
            if canon(data) != before:
                write_json(self.home / "state.json", data)
        finally:
            with contextlib.suppress(OSError):
                lock.unlink()

    def read_state(self) -> dict:
        return read_json(self.home / "state.json") or {"tasks": {}, "packs": {}}

    def task(self, tid: str, *statuses: str) -> dict:
        t = self.read_state()["tasks"].get(tid)
        if not t:
            raise Stop(f"карточки {tid} нет", "список карточек: mscli status")
        if statuses and t["status"] not in statuses:
            raise Stop(f"{tid} сейчас в состоянии «{t['status']}», а нужно «{' или '.join(statuses)}»",
                       "что делать дальше, покажет mscli status")
        return t

    def log(self, what: str, **data) -> None:
        line = json.dumps({"at": now(), "what": what, **data}, ensure_ascii=False)
        with open(self.home / "log.jsonl", "a", encoding="utf-8") as f:
            f.write(line + "\n")

    # --- отпечаток кода и подписи ------------------------------------------------

    def code_hash(self, ref: str) -> str:
        """Отпечаток всего проекта, кроме бумаг карточек и выпусков.
        Поэтому отчёт можно дописать, а вот правка кода сжигает проверки и подпись."""
        lines = [x for x in git(self.root, "ls-tree", "-r", "-z", ref).split("\0") if x
                 and not x.split("\t", 1)[1].startswith((TASKS + "/", RELEASES + "/"))]
        return sha("\n".join(lines))

    def last_release(self, ref: str) -> dict | None:
        names = [n for n in git(self.root, "ls-tree", "-r", "--name-only", ref, RELEASES + "/", ok=False).split()
                 if re.search(r"/P-\d+\.json$", n)]
        if not names:
            return None
        name = max(names, key=lambda n: int(re.search(r"\d+", n.rsplit("/", 1)[-1]).group()))
        try:
            return json.loads(show(self.root, ref, name) or "null")
        except ValueError:
            return None

    def signed_state(self, ref: str) -> str:
        """Пусто, если состояние ветки подписано человеком. Иначе причина."""
        at = rev(self.root, ref)
        if at not in self._signed:
            self._signed[at] = self._signed_state(at)
        return self._signed[at]

    def _signed_state(self, ref: str) -> str:
        rel = self.last_release(ref)
        if not rel:
            return "нет ни одного подписанного выпуска"
        sig = rel.pop("sig", "")
        if not sign.verify(self.key, rel, sig):
            return f"подпись выпуска {rel.get('id')} неверна"
        if rel["code"] != self.code_hash(ref):
            return f"код отличается от подписанного в {rel['id']}"
        return ""

    def landed(self, ref: str | None = None) -> set[str]:
        """Карточки, которые уже приняты в главную ветку."""
        ref = rev(self.root, ref or self.main_ref)
        out: set[str] = set()
        for name in git(self.root, "ls-tree", "-r", "--name-only", ref, RELEASES + "/", ok=False).split():
            try:
                out |= {t["id"] for t in json.loads(show(self.root, ref, name) or "{}").get("tasks", [])}
            except (ValueError, KeyError, TypeError):
                pass
        return out

    # --- аварийная пауза -----------------------------------------------------------

    def paused(self) -> dict | None:
        o = read_json(self.home / "pause.json")
        if not o:
            return None
        sig = o.pop("sig", "")
        if o.get("until", 0) > time.time() and sign.verify(self.key, o, sig):
            return o
        return None


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def human() -> None:
    """Подпись ставит человек в своём терминале. У агента терминала нет."""
    if not (sys.stdin and sys.stdin.isatty() and sys.stdout.isatty()):
        raise Stop("это действие делает только человек в своём терминале",
                   "агенту: остановись и попроси человека выполнить команду самому")


def ask_phrase(key: dict) -> str:
    human()
    for _ in range(3):
        phrase = getpass.getpass("Кодовая фраза (при вводе не видна): ")
        if sign.right_phrase(phrase, key):
            return phrase
        print("Фраза не подошла.")
    raise Stop("кодовая фраза не подошла три раза")


def clean(wt) -> None:
    dirty = git(wt, "status", "--porcelain", "--untracked-files=all").splitlines()
    if dirty:
        raise Stop("есть несохранённые правки", "сделайте commit (или добавьте лишнее в .gitignore)",
                   [d.strip() for d in dirty[:10]])


def ancestor(repo, old: str, new: str) -> bool:
    return git_ok(repo, "merge-base", "--is-ancestor", old, new)
