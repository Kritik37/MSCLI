"""Команды MSCLI."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__, flow, gate, guard, hooks, menu
from . import install as inst
from . import plan as plan_mod
from .project import Project, human
from .util import Stop, read_json


def _utf8() -> None:
    enc = os.environ.get("MSCLI_ENCODING", "utf-8")
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding=enc, errors="replace")


def _home_project() -> Project:
    """Сторож и хуки лежат внутри .git проекта и знают его без поиска."""
    home = inst.package_dir().parent.parent
    cfg = read_json(home / "config.json")
    return Project(cfg["root"]) if cfg else Project(".")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mscli", description="Пайплайн для работы с ИИ-агентами: пропущенный шаг не пускает дальше")
    p.add_argument("--version", action="version", version=f"MSCLI {__version__}")
    s = p.add_subparsers(dest="cmd", metavar="команда")

    def add(name, text, *args, **kw):
        c = s.add_parser(name, help=text, description=text)
        for a, k in args:
            c.add_argument(*a, **k)
        return c

    tid = (["id"], {"help": "номер, например T-001"})
    add("init", "ЧЕЛОВЕК: настроить проект. Без ключей спросит всё сам, с ключами ставит молча",
        (["--main"], {"default": "", "help": "главная ветка, по умолчанию текущая"}),
        (["--check"], {"action": "append", "help": "команда проверки проекта, можно несколько раз"}),
        (["--github"], {"action": "store_true", "help": "добавить проверку в GitHub Actions (нужны минуты Actions)"}))
    add("install", "подключить хуки и сторожа на этом компьютере (после git clone)")
    add("upgrade", "ЧЕЛОВЕК: обновить движок в проекте")
    add("status", "где что стоит и чей следующий шаг")
    add("doctor", "проверить, что защита подключена")
    add("new", "завести карточку", (["title"], {}), (["--type"], {"default": plan_mod.CODE, "help": "код, рефакторинг, документы, мелочь"}))
    add("plan", "проверить план карточки", tid)
    add("approve", "ЧЕЛОВЕК: подписать план T-… или пакет P-…", tid,
        (["--verdict"], {"action": "store_true", "help": "решить спор со Скептиком"}))
    add("start", "взять карточку в работу", tid, (["--agent"], {"required": True, "help": "claude, codex, antigravity"}))
    add("release", "отпустить карточку", tid)
    add("stuck", "остановиться и позвать человека", tid, (["--why"], {"required": True}))
    add("reopen", "вернуть карточку в работу", tid)
    add("drop", "ЧЕЛОВЕК: снять карточку (ветка сохранится)", tid)
    add("brief", "готовое задание агенту", tid, (["--role"], {"default": "", "help": "architect, implementer, integrator"}))
    add("verify", "запустить проверки, откат и поломки", tid)
    add("review", "отзыв Скептика", tid,
        (["--with"], {"dest": "who", "help": "запустить: claude или codex"}),
        (["--prompt"], {"action": "store_true", "help": "напечатать задание, чтобы вставить в новый чат"}),
        (["--file"], {"help": "принять ответ из файла"}), (["--by"], {"help": "кто ответил"}))
    add("submit", "сдать карточку", tid)
    add("pack", "собрать сданные карточки и проверить вместе", (["ids"], {"nargs": "*"}),
        (["--try"], {"dest": "trial", "action": "store_true", "help": "пробная сборка, ничего не сохраняет"}),
        (["--adopt"], {"action": "store_true", "help": "принять коммиты, слитые мимо MSCLI"}),
        (["--from"], {"dest": "from_ref", "default": "", "help": "например origin/main"}))
    add("pause", "ЧЕЛОВЕК: временно отключить защиту", (["--minutes"], {"type": int, "default": 30}), (["--why"], {"required": True}))
    add("guard-config", "показать настройки сторожа для вставки вручную")
    add("ci", "проверка в GitHub Actions: карточка или главная ветка", (["--branch"], {"required": True}))
    g = s.add_parser("guard")
    g.add_argument("--agent", required=True, choices=["claude", "codex", "antigravity"])
    h = s.add_parser("hook")
    h.add_argument("name")
    h.add_argument("rest", nargs="*")
    return p


def ci(branch: str) -> None:
    """На сервере нет .git/mscli: собираем временную установку с ключом из главной ветки."""
    pr = inst.install(".")
    if branch == pr.main:
        why = pr.signed_state("HEAD")
        if why:
            raise Stop(f"ветка {branch}: {why}")
        print(f"Ветка {branch} подписана.")
        return
    if not branch.startswith("task/"):
        print("Не карточка, проверять нечего.")
        return
    tid = branch.split("/", 1)[1]
    plan, bad = gate.static_problems(pr, tid, "HEAD")
    if bad:
        raise Stop(f"{tid} не готова", "", bad)
    ev = gate.verify(pr, tid, pr.root, gate.base_of(pr, "HEAD"), "HEAD", plan)
    if ev["problems"]:
        raise Stop(f"{tid}: проверка не пройдена", "", ev["problems"])
    print(f"{tid}: всё зелёное.")


FIRST_PLAN = "Паспорт проекта"


def dispatch(a) -> None:
    if a.cmd == "init" and not (a.main or a.check or a.github):
        return menu.screen(menu.wizard(Path(".")))
    if a.cmd == "init":
        pr = inst.init(".", a.main, a.check, github=a.github)
        tid = flow.new(pr, FIRST_PLAN, plan_mod.DOCS, inst.template("plan-passport.md"))
        print(f"\nПервая карточка уже заведена: {tid}. Подпишите её план: .\\mscli approve {tid}\n"
              f"Потом дайте агенту текст: .\\mscli brief {tid}\n"
              "В Codex один раз подтвердите хуки проекта командой /hooks, в Antigravity отметьте папку доверенной.")
        return
    if a.cmd == "install":
        pr = inst.install(".")
        print("Хуки и сторож подключены.")
        for ok, text in inst.doctor(pr):
            print(("  есть  " if ok else "  НЕТ   ") + text)
        return
    if a.cmd == "ci":
        return ci(a.branch)
    pr = Project(".")
    if a.cmd not in ("status", "doctor", "guard-config"):
        gate.recover(pr)
    tid = getattr(a, "id", "").upper().replace("Т-", "T-").replace("Р-", "P-")  # русские Т и Р тоже годятся
    if a.cmd == "status":
        print(flow.status(pr))
    elif a.cmd == "doctor":
        res = inst.doctor(pr)
        for ok, text in res:
            print(("  есть  " if ok else "  НЕТ   ") + text)
        if not all(ok for ok, _ in res):
            raise Stop("часть защиты не работает", "строки с «НЕТ» выше")
    elif a.cmd == "upgrade":
        inst.upgrade(pr)
    elif a.cmd == "new":
        tid = flow.new(pr, a.title, a.type)
        print(f"{tid} заведена. Папка: {pr.worktree(tid)}\nПлан: docs/tasks/{tid}/plan.md. Дать агенту: mscli brief {tid}")
    elif a.cmd == "plan":
        p, bad = flow.read_plan(pr, tid)
        if bad:
            raise Stop(f"план {tid} не готов", "допишите и повторите", bad)
        print(flow.plan_card(tid, p) + f"\n\nПлан заполнен. Человек подписывает: mscli approve {tid}")
    elif a.cmd == "approve":
        if tid.startswith("P-"):
            flow.approve_pack(pr, tid)
        elif a.verdict:
            flow.approve_verdict(pr, tid)
            print("Решение записано. Агенту: mscli submit " + tid)
        else:
            flow.approve_plan(pr, tid)
            print(f"План подписан. Агенту: mscli start {tid} --agent …")
    elif a.cmd == "start":
        flow.start(pr, tid, a.agent.lower())
        print(flow.brief(pr, tid))
    elif a.cmd == "release":
        flow.release(pr, tid)
        print(f"{tid} свободна.")
    elif a.cmd == "stuck":
        flow.stuck(pr, tid, a.why)
        print(f"{tid} остановлена, человек увидит причину в mscli status. Больше ничего не делай и напиши ему.")
    elif a.cmd == "reopen":
        flow.reopen(pr, tid)
        print(f"{tid} снова в работе.")
    elif a.cmd == "drop":
        human()
        print(f"{tid} снята, ветка сохранена как {flow.drop(pr, tid)}")
    elif a.cmd == "brief":
        print(flow.brief(pr, tid, a.role))
    elif a.cmd == "verify":
        flow.verify(pr, tid)
        print(f"{tid}: проверка пройдена. Дальше {flow.next_step(pr, tid, pr.task(tid))}")
    elif a.cmd == "review":
        if a.who:
            show_review(flow.review_run(pr, tid, a.who))
        elif a.file:
            if not a.by:
                raise Stop("не сказано, кто Скептик", "добавьте --by codex")
            show_review(flow.review_add(pr, tid, a.by, Path(a.file).read_text("utf-8-sig")))
        else:
            print(flow.review_prompt(pr, tid))
    elif a.cmd == "submit":
        flow.submit(pr, tid)
        print(f"{tid} сдана. Дальше: mscli pack")
    elif a.cmd == "pack":
        pid = flow.pack(pr, [i.upper() for i in a.ids], a.trial, a.adopt, a.from_ref)
        if not a.trial:
            print(f"\n{flow.pack_card(flow.manifest_of(pr, pid))}\n\nПосмотреть файлы: {pr.worktree(pid)}\nПакет {pid} ждёт человека: mscli approve {pid}")
    elif a.cmd == "pause":
        flow.pause(pr, a.minutes, a.why)
        print(f"Пауза {a.minutes} мин.")
    elif a.cmd == "guard-config":
        for agent, rel in inst.AGENT_FILES.items():
            print(f"--- {rel}\n" + json.dumps(inst.agent_config(pr.home, agent, {}), ensure_ascii=False, indent=2))


def show_review(r: dict) -> None:
    stops = [f for f in r["findings"] if f["severity"] == "stop"]
    for f in r["findings"]:
        print(f"[{'СТОП' if f['severity'] == 'stop' else 'мелочь'}] {f['file']}:{f['line']} {f['claim']}")
    print("Сдавать нельзя: исправьте, commit, mscli verify и ещё раз mscli review." if stops
          else f"Скептик не против. Дальше: отчёт и mscli submit {r['task']}")


def main(argv: list[str] | None = None) -> int:
    _utf8()
    argv = sys.argv[1:] if argv is None else argv
    p = parser()
    a = p.parse_args(argv)
    try:
        if a.cmd == "guard":
            return guard.main(_home_project(), a.agent)
        if a.cmd == "hook":
            return hooks.main(_home_project(), a.name, a.rest)
        if not a.cmd:
            if sys.stdin and sys.stdin.isatty() and sys.stdout.isatty():
                menu.open_any()
            else:
                p.print_help()
            return 0
        dispatch(a)
        return 0
    except Stop as e:
        print(str(e), file=sys.stderr)
        if not a.cmd and os.name == "nt" and sys.stdin.isatty():
            input("Enter: закрыть окно")  # запускали двойным щелчком, иначе текст не успеть прочитать
        return 1
    except KeyboardInterrupt:
        print("\nПрервано.", file=sys.stderr)
        return 130
