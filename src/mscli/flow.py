"""Путь карточки: план -> подпись -> работа -> проверка -> Скептик -> сдача -> пакет -> подпись -> главная ветка."""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import time
from pathlib import Path

from . import gate, sign
from . import plan as plan_mod
from .install import agent_files, template
from .project import (ACTIVE, DONE, DROPPED, PASSPORT, PLAN, READY, RELEASES, STUCK, TASKS, WORK, Project,
                      ancestor, ask_phrase, clean, human, now)
from .util import Stop, git, git_ok, match, norm, overlap, rev, sha, show, write, write_json


def commit(wt, message: str, *paths: str) -> None:
    """Сохранить бумаги, которые пишет сам MSCLI."""
    git(wt, "add", "-f", "--", *paths)
    if git(wt, "diff", "--cached", "--name-only", "--", *paths).strip():
        git(wt, "commit", "--no-verify", "-q", "-m", message, "--", *paths)


def passport_problem(pr: Project, ref: str | None = None) -> str:
    text = show(pr.root, ref or pr.main_ref, PASSPORT)
    if text is None:
        return f"нет паспорта проекта {PASSPORT}"
    if plan_mod.BLANK in text:
        return f"паспорт проекта {PASSPORT} заполнен не до конца"
    empty = [p.partition("\n")[0].strip() for p in re.split(r"^## +", norm(text), flags=re.M)[1:]
             if not p.partition("\n")[2].strip()]
    return f"в паспорте проекта пустые разделы: {', '.join(empty)}" if empty else ""


# --- карточка ---------------------------------------------------------------------

def _next_id(pr: Project, st: dict, letter: str) -> str:
    names = list(st["tasks"]) + list(st["packs"])
    names += git(pr.root, "for-each-ref", "--format=%(refname)").split()
    names += git(pr.root, "ls-tree", "-r", "--name-only", pr.main_ref, "docs/", ok=False).split()
    nums = [int(n) for name in names for n in re.findall(rf"\b{letter}-(\d+)", name)]
    return f"{letter}-{max(nums, default=-1 if letter == 'P' else 0) + 1:03d}"


def new(pr: Project, title: str, kind: str = plan_mod.CODE, plan_text: str | None = None) -> str:
    ask = " ".join(title.split())
    title = ask if len(ask) <= 80 else ask[:77].rsplit(" ", 1)[0] + "…"
    if not ask:
        raise Stop("не сказано, что сделать", 'mscli new "Что сделать"')
    if kind not in plan_mod.KINDS:
        raise Stop(f"неизвестный тип «{kind}»", "типы: код, рефакторинг, документы, мелочь")
    kind, pol = plan_mod.KINDS[kind], pr.policy
    why = pr.signed_state(pr.main_ref)
    if why:
        raise Stop(f"главная ветка {pr.main} не подписана: {why}", "человек: mscli pack --adopt, затем mscli approve P-…")
    with pr.state() as st:
        active = [t for t, d in st["tasks"].items() if d["status"] in ACTIVE]
        if len(active) >= pol.limits["max_active"]:
            raise Stop(f"уже открыто карточек: {len(active)} ({', '.join(active)}), предел {pol.limits['max_active']}",
                       "сначала сдайте или снимите одну. Больше агентов одновременно обычно не ускоряет, а путает")
        tid = _next_id(pr, st, "T")
        wt = pr.worktree(tid)
        git(pr.root, "worktree", "add", "-q", "-b", pr.branch(tid), str(wt), pr.main_ref)
        st["tasks"][tid] = {"title": title, "kind": kind, "status": PLAN, "agent": "", "session": "", "lease": 0,
                            "area": "", "scope": [], "created": now(), "why": ""}
    text = plan_text or template("plan-small.md" if kind == plan_mod.SMALL else "plan.md")
    text = text.replace("{{ID}}", tid).replace("{{TITLE}}", title).replace("{{KIND}}", kind).replace("{{ASK}}", ask)
    write(pr.folder(tid) / "plan.md", text)
    commit(wt, f"{tid}: карточка", f"{TASKS}/{tid}/plan.md")
    agent_files(pr, wt)
    pr.log("new", task=tid, title=title)
    return tid


def read_plan(pr: Project, tid: str) -> tuple[plan_mod.Plan, list[str]]:
    f = pr.folder(tid) / "plan.md"
    if not f.exists():
        raise Stop(f"нет файла {f}")
    p = plan_mod.parse(f.read_text("utf-8"))
    base = gate.base_of(pr, pr.branch(tid))
    bad = plan_mod.check(p, pr.policy, pr.root, base)
    known = set(pr.read_state()["tasks"]) | pr.landed()
    bad += [f"«Зависит от»: карточки {n} нет" for n in p.needs if n not in known]
    return p, bad


def plan_card(tid: str, p: plan_mod.Plan) -> str:
    out = [f"{tid}. {p.title}   [{p.kind}, {p.estimate or '?'} мин{', ВЫСОКИЙ РИСК' if p.high_risk else ''}]",
           "", "Цель: " + p.section("цель"), "", "Готово, когда:"]
    out += [f"  {c.id}. {c.text}   ({c.run or 'проверяете глазами'})" for c in p.criteria]
    out += ["", "Можно менять: " + ", ".join(p.scope)]
    if p.needs:
        out.append("Ждёт карточки: " + ", ".join(p.needs))
    for title, items in (("ВНИМАНИЕ, правит защищённые файлы", p.protected), ("ВНИМАНИЕ, меняет старые тесты", p.old_tests),
                         ("ВНИМАНИЕ, поднимает потолок кода до", [str(p.max_code)] if p.max_code else [])):
        if items:
            out.append(f"{title}: {', '.join(items)}")
    ready = re.search(r"готовое:\s*(\S.*)", p.section("что уже есть"), re.I)
    if ready:
        out += ["", "Готовое вместо своего кода: " + ready.group(1)]
    for name in ("Не делаю", "Догадки"):
        if p.section(name.lower()):
            out += ["", f"{name}:", p.section(name.lower())]
    return "\n".join(out)


def approve_plan(pr: Project, tid: str, phrase: str | None = None) -> None:
    t = pr.task(tid, PLAN, WORK, STUCK)
    p, bad = read_plan(pr, tid)
    if p.kind == plan_mod.SMALL:
        raise Stop("мелочь в подписи плана не нуждается", f"mscli start {tid} --agent …")
    if bad:
        raise Stop(f"план {tid} ещё не готов к подписи", "пусть агент допишет план", bad)
    if phrase is None:
        human()
        print("\n" + plan_card(tid, p) + "\n")
        phrase = ask_phrase(pr.key)
    data = {"kind": "plan", "task": tid, "plan": sha(p.text), "at": now()}
    wt = pr.worktree(tid)
    write_json(pr.folder(tid) / "plan.sig.json", {**data, "sig": sign.sign(phrase, pr.key, data)})
    commit(wt, f"{tid}: план подписан", f"{TASKS}/{tid}/plan.md", f"{TASKS}/{tid}/plan.sig.json")
    if t["status"] == STUCK:
        with pr.state() as st:
            st["tasks"][tid].update(status=WORK, why="", scope=p.scope + p.protected, area=p.area)
    pr.log("approve-plan", task=tid)


def approve_verdict(pr: Project, tid: str, phrase: str | None = None) -> None:
    """Человек как арбитр: принять код, хотя Скептик против."""
    pr.task(tid, WORK)
    ref = pr.branch(tid)
    if phrase is None:
        human()
        for r in gate.reviews(pr, tid, ref):
            for f in r["findings"]:
                print(f"{r['reviewer']} [{f['severity']}] {f['file']}:{f['line']} {f['claim']}\n    {f['quote']}")
        print("\nВы принимаете код как есть, замечания выше остаются.")
        phrase = ask_phrase(pr.key)
    data = {"kind": "verdict", "task": tid, "code": pr.code_hash(ref), "at": now()}
    write_json(pr.folder(tid) / "verdict.sig.json", {**data, "sig": sign.sign(phrase, pr.key, data)})
    commit(pr.worktree(tid), f"{tid}: решение человека по отзыву", f"{TASKS}/{tid}/verdict.sig.json")
    pr.log("approve-verdict", task=tid)


def _busy(pr: Project, st: dict, tid: str, p: plan_mod.Plan) -> list[str]:
    """Кто уже держит этот модуль или эти файлы."""
    files, out = plan_mod.files_at(pr.root, pr.main_ref), []
    for other, d in st["tasks"].items():
        if other == tid or d["status"] not in (WORK, READY, STUCK):
            continue
        if d["area"] and p.area and d["area"].lower() == p.area.lower():
            out.append(f"модуль «{p.area}» держит {other} ({d['agent'] or 'никто'}, {d['status']})")
        hits = overlap(p.scope + p.protected, d["scope"], files)
        if hits:
            out.append(f"общие файлы с {other}: {', '.join(hits[:4])}")
    return out


def start(pr: Project, tid: str, agent: str, say=print) -> None:
    t = pr.task(tid, PLAN, WORK)
    pol, wt, ref = pr.policy, pr.worktree(tid), pr.branch(tid)
    p, bad = read_plan(pr, tid)
    if bad:
        raise Stop(f"план {tid} не готов", f"допишите {TASKS}/{tid}/plan.md", bad)
    problem = gate.plan_problem(pr, tid, ref, p)
    if problem:
        raise Stop(f"{tid}: {problem}", f"человек: mscli approve {tid}")
    if t["status"] == WORK and t["agent"] and t["agent"] != agent and t["lease"] > time.time():
        raise Stop(f"{tid} держит {t['agent']}, ещё {int((t['lease'] - time.time()) / 60) + 1} мин",
                   f"дождитесь или пусть он отпустит: mscli release {tid}")
    if p.kind != plan_mod.DOCS:
        why = passport_problem(pr)
        if why:
            raise Stop(why, "сначала закройте карточку «Паспорт проекта»: без него агент гадает, что строит")
        if not pol.checks:
            raise Stop("в проекте нет ни одной проверки", "впишите команду тестов в .mscli/policy.json, поле checks")
    landed = pr.landed()
    wait = [n for n in p.needs if n not in landed]
    if wait:
        raise Stop(f"{tid} ждёт: {', '.join(wait)}", "зависимая карточка начинается только после приёмки первой")
    with pr.state() as st:
        busy = _busy(pr, st, tid, p)
        if busy:
            raise Stop(f"{tid} нельзя начать рядом с другой работой", "дождитесь приёмки или разведите файлы в плане", busy)
        st["tasks"][tid].update(status=WORK, agent=agent, session="", area=p.area, scope=p.scope + p.protected,
                                lease=time.time() + 60 * pol.limits["lease_minutes"], started=now())
    if not ancestor(pr.root, pr.main_sha, ref):
        git(wt, "merge", "--no-edit", "--no-verify", "-q", pr.main_ref)
        say(f"Подтянул свежую ветку {pr.main}.")
    if t["status"] == PLAN and p.kind != plan_mod.SMALL and not (pr.folder(tid) / "report.md").exists():
        write(pr.folder(tid) / "report.md", template("report.md").replace("{{ID}}", tid).replace("{{TITLE}}", p.title))
        commit(wt, f"{tid}: заготовка отчёта", f"{TASKS}/{tid}/report.md")
    if pol.setup and t["status"] == PLAN:
        say(f"Готовлю папку: {pol.setup}")
        r = gate.run(pol.setup, wt, pol.timeout_sec, pr.root, gate.port_env(pr, tid))
        if not r["ok"]:
            raise Stop("команда подготовки setup не прошла", "проверьте .mscli/policy.json", [r["tail"]])
    pr.log("start", task=tid, agent=agent)


def release(pr: Project, tid: str) -> None:
    pr.task(tid, WORK)
    with pr.state() as st:
        st["tasks"][tid].update(lease=0, session="", agent="")
    pr.log("release", task=tid)


def stuck(pr: Project, tid: str, why: str) -> None:
    pr.task(tid, PLAN, WORK)
    if len(why.strip()) < 10:
        raise Stop("напишите причину целой фразой", f'mscli stuck {tid} --why "что мешает и что нужно решить"')
    with pr.state() as st:
        st["tasks"][tid].update(status=STUCK, why=why.strip(), lease=0, session="")
    pr.log("stuck", task=tid, why=why)


def answer(pr: Project, tid: str, text: str) -> None:
    """Ответ человека остановившемуся агенту: ляжет в папку карточки и попадёт в brief."""
    t = pr.task(tid, STUCK)
    f = pr.folder(tid) / "answers.md"
    old = f.read_text("utf-8") if f.exists() else ""
    write(f, old + f"- {now()[:16]} Вопрос: {t['why']}\n  Ответ человека: {' '.join(text.split())}\n")
    commit(pr.worktree(tid), f"{tid}: ответ человека", f"{TASKS}/{tid}/answers.md")
    signed = (pr.folder(tid) / "plan.sig.json").exists()
    if signed:
        reopen(pr, tid)
    else:
        with pr.state() as st:
            st["tasks"][tid].update(status=PLAN, why="")


def reopen(pr: Project, tid: str) -> None:
    pr.task(tid, READY, STUCK)
    with pr.state() as st:
        st["tasks"][tid].update(status=WORK, why="", lease=time.time() + 60 * pr.policy.limits["lease_minutes"], session="")
    pr.log("reopen", task=tid)


def drop(pr: Project, tid: str) -> str:
    """Снять карточку. Работа не теряется: ветка остаётся под именем dropped/…"""
    pr.task(tid, *ACTIVE)
    wt = pr.worktree(tid)
    if wt.exists():
        clean(wt)
    _remove_worktree(pr, wt)
    keep = f"dropped/{tid}"
    git(pr.root, "branch", "-m", pr.branch(tid), keep)
    with pr.state() as st:
        st["tasks"][tid].update(status=DROPPED, lease=0, session="", scope=[])
    pr.log("drop", task=tid)
    return keep


# --- проверка, отзыв, сдача ------------------------------------------------------------

def verify(pr: Project, tid: str, say=print) -> dict:
    pr.task(tid, WORK)
    wt, ref = pr.worktree(tid), pr.branch(tid)
    clean(wt)
    plan = gate.load_plan(pr, tid, ref)
    problem = gate.plan_problem(pr, tid, ref, plan)
    base = gate.base_of(pr, ref)
    bad = ([problem] if problem else []) + gate.diff_problems(pr, tid, ref, plan)
    if not gate.changes(pr.root, base, ref):
        bad.append("в карточке ещё нет сохранённых правок (commit)")
    if bad:
        raise Stop(f"{tid}: границы нарушены, команды не запускал", "исправьте и повторите mscli verify", bad)
    say(f"{tid}: проверяю")
    ev = gate.verify(pr, tid, wt, base, ref, plan, say)
    write_json(pr.folder(tid) / "evidence.json", ev)
    commit(wt, f"{tid}: проверка {'пройдена' if not ev['problems'] else 'не пройдена'}", f"{TASKS}/{tid}/evidence.json")
    with pr.state() as st:
        st["tasks"][tid]["lease"] = time.time() + 60 * pr.policy.limits["lease_minutes"]
    pr.log("verify", task=tid, ok=not ev["problems"])
    if ev["problems"]:
        raise Stop(f"{tid}: проверка не пройдена", "исправьте причину, не тест", ev["problems"])
    return ev


def evidence_problem(pr: Project, tid: str, ref: str) -> str:
    raw = show(pr.root, ref, f"{TASKS}/{tid}/evidence.json")
    if raw is None:
        return "проверка ещё не запускалась"
    ev = json.loads(raw)
    if ev.get("code") != pr.code_hash(ref):
        return "код изменился после проверки"
    return "проверка не пройдена" if ev.get("problems") else ""


def _round(pr: Project, tid: str, ref: str) -> tuple[int, dict | None]:
    """Номер круга по отпечатку кода и последний отзыв на прошлый код."""
    code, seen, last = pr.code_hash(ref), [], None
    for r in gate.reviews(pr, tid, ref):
        if r["code"] not in seen:
            seen.append(r["code"])
        if r["code"] != code:
            last = r
    return (seen.index(code) + 1 if code in seen else len(seen) + 1), last


def review_prompt(pr: Project, tid: str) -> str:
    """Задание Скептику собирает программа: автор кода не может ничего в него дописать."""
    pr.task(tid, WORK)
    wt, ref = pr.worktree(tid), pr.branch(tid)
    clean(wt)
    problem = evidence_problem(pr, tid, ref)
    if problem:
        raise Stop(f"{tid}: {problem}, Скептика звать рано", f"mscli verify {tid}")
    plan, base = gate.load_plan(pr, tid, ref), gate.base_of(pr, ref)
    n, last = _round(pr, tid, ref)
    limit = pr.policy.review["max_rounds"]
    if n > limit:
        raise Stop(f"{tid}: Скептик смотрел уже {limit} раза", f"решает человек: mscli approve {tid} --verdict")
    if n == 1 or not last:
        focus = "Это первый и единственный полный просмотр. Проверь каждое условие K и ищи то, что сломается у пользователя."
        diff_from = base
    else:
        stops = [f for f in last["findings"] if f["severity"] == "stop"]
        focus = ("Это проверка исправлений, а не новый полный просмотр. Проверь, что закрыты находки ниже, и что "
                 "исправления ничего не сломали. Новые мелочи не ищи.\n\n" +
                 json.dumps(stops, ensure_ascii=False, indent=1))
        diff_from = base
    paths = [c["path"] for c in gate.changes(pr.root, base, ref)]
    diff = git(pr.root, "diff", "--no-renames", diff_from, ref, "--", *paths)
    if len(diff) > 120_000:
        diff = diff[:120_000] + "\n… дальше обрезано, открой файлы сам"
    crit = "\n".join(f"- {c.id}: {c.text}" + (f" (команда `{c.run}` уже зелёная)" if c.run else "") for c in plan.criteria)
    text = template("skeptic-prompt.md")
    for k, v in {"ID": tid, "GOAL": plan.section("цель"), "CRITERIA": crit, "NOT": plan.section("не делаю") or "нет",
                 "LINKS": plan.section("карта связей") or "нет", "FOCUS": focus, "FOLDER": str(wt),
                 "FILES": "\n".join(f"- {x}" for x in paths), "DIFF": diff}.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def _json_from(text: str) -> dict:
    blocks = re.findall(r"```(?:json)?\s*\n(\{.*?\})\s*\n```", text, re.S) or re.findall(r"(\{.*\})", text, re.S)
    for b in reversed(blocks):
        with contextlib.suppress(ValueError):
            return json.loads(b)
    raise Stop("в ответе Скептика нет блока JSON", "запустите отзыв ещё раз", [text.strip()[-400:]])


def review_add(pr: Project, tid: str, by: str, text: str, by_mscli: bool = False) -> dict:
    pr.task(tid, WORK)
    wt, ref = pr.worktree(tid), pr.branch(tid)
    clean(wt)
    plan, data = gate.load_plan(pr, tid, ref), _json_from(text)
    bad = gate.check_review(pr, tid, ref, plan, data)
    if bad:
        raise Stop("отзыв не принят: слова Скептика не сходятся с кодом", "попросите Скептика исправить ответ", bad)
    n = len(gate.reviews(pr, tid, ref)) + 1
    out = {"task": tid, "code": pr.code_hash(ref), "reviewer": by.lower(), "clean_context": by_mscli, "at": now(),
           "checked": data["checked"], "findings": data["findings"]}
    write_json(pr.folder(tid) / f"review-{n}.json", out)
    commit(wt, f"{tid}: отзыв Скептика {n} ({by})", f"{TASKS}/{tid}/review-{n}.json")
    pr.log("review", task=tid, by=by, stops=sum(f["severity"] == "stop" for f in out["findings"]))
    return out


def review_run(pr: Project, tid: str, name: str, say=print) -> dict:
    """Запустить Скептика отдельным процессом: рассуждений автора он не видит."""
    cmds = pr.policy.review["reviewers"]
    if name not in cmds:
        raise Stop(f"Скептик «{name}» не описан", f"в .mscli/policy.json есть: {', '.join(cmds)}")
    prompt, wt = review_prompt(pr, tid), pr.worktree(tid)
    say(f"Скептик {name} читает код {tid}, жду ответа")
    r = gate.run(cmds[name], wt, pr.policy.timeout_sec, pr.root, gate.port_env(pr, tid), stdin=prompt)
    if git(wt, "status", "--porcelain").strip():
        raise Stop("Скептик изменил файлы, хотя должен только читать", f"посмотрите git status в {wt} и уберите правки")
    if not r["ok"]:
        raise Stop(f"Скептик {name} не ответил (код {r['code']})",
                   f"проверьте вход в {name} или спросите вручную: mscli review {tid} --prompt", [r["tail"]])
    return review_add(pr, tid, name, r["output"], by_mscli=True)


def submit(pr: Project, tid: str) -> None:
    pr.task(tid, WORK)
    ref = pr.branch(tid)
    clean(pr.worktree(tid))
    _, bad = gate.static_problems(pr, tid, ref)
    ev = evidence_problem(pr, tid, ref)
    if ev:
        bad.append(ev)
    if bad:
        raise Stop(f"{tid} сдавать рано", "закройте пункты и повторите mscli submit", bad)
    with pr.state() as st:
        st["tasks"][tid].update(status=READY, lease=0, session="")
    pr.log("submit", task=tid)


# --- пакет и главная ветка ----------------------------------------------------------------

def _remove_worktree(pr: Project, wt: Path) -> bool:
    if wt.exists() and not git_ok(pr.root, "worktree", "remove", "--force", str(wt)):
        shutil.rmtree(wt, ignore_errors=True)
    git(pr.root, "worktree", "prune", ok=False)
    return not wt.exists()


def _section(text: str | None, name: str) -> str:
    m = re.search(rf"^## +{re.escape(name)}\s*\n(.*?)(?=^## |\Z)", norm(text or ""), re.S | re.M)
    return m.group(1).strip() if m else ""


def pack(pr: Project, ids: list[str], trial=False, adopt=False, from_ref: str = "", say=print) -> str:
    """Свести карточки вместе и проверить всё заново на общем коде. Записям агентов здесь не верим."""
    st, pol = pr.read_state(), pr.policy
    base = rev(pr.root, from_ref) if from_ref else pr.main_sha
    if not base:
        raise Stop(f"нет ветки {from_ref}", "сначала git fetch")
    why = pr.signed_state(base)
    if adopt:
        if not why:
            raise Stop("эта ветка уже подписана, принимать нечего")
        if not ancestor(pr.root, pr.main_sha, base):
            raise Stop(f"{from_ref or pr.main} разошлась с вашей веткой {pr.main}", "сначала разберитесь, какие коммиты потеряются")
        ids = []
    else:
        if why:
            raise Stop(f"ветка {pr.main} сдвинута мимо MSCLI: {why}", "человек: mscli pack --adopt, затем mscli approve P-…")
        ids = ids or [t for t, d in st["tasks"].items() if d["status"] == READY]
        if not ids:
            raise Stop("нет сданных карточек", "что осталось сделать, покажет mscli status")
    plans = {}
    for tid in ids:
        pr.task(tid, *((WORK, READY) if trial else (READY,)))
        if not trial:
            plans[tid], bad = gate.static_problems(pr, tid, pr.branch(tid))
            if bad:
                raise Stop(f"{tid} не проходит в пакет", f"mscli reopen {tid} и исправить", bad)
    with pr.state() as s:
        pid = _next_id(pr, s, "P")
        s["packs"][pid] = {"status": "сборка", "tasks": ids, "at": now()}
    wt, ref, done = pr.worktree(pid), pr.branch(pid), False
    git(pr.root, "worktree", "add", "-q", "-b", ref, str(wt), base)
    try:
        for tid in ids:
            say(f"Свожу {tid}")
            if not git_ok(wt, "merge", "--no-ff", "--no-verify", "-q", "-m", f"{tid}: {st['tasks'][tid]['title']}", pr.branch(tid)):
                files = git(wt, "diff", "--name-only", "--diff-filter=U", ok=False).split()
                raise Stop(f"{tid} не сводится с остальными", f"mscli reopen {tid}, в его папке: git merge {pr.main}", files)
        if pol.setup:
            say(f"Готовлю папку: {pol.setup}")
            r = gate.run(pol.setup, wt, pol.timeout_sec, pr.root)
            if not r["ok"]:
                raise Stop("команда подготовки setup не прошла", "", [r["tail"]])
        head, checks, cards, bad = rev(wt, "HEAD"), [], [], []
        docs_only = bool(plans) and all(p.kind == plan_mod.DOCS for p in plans.values())
        for c in ([] if docs_only else pol.checks):
            say(f"  {c['name']}: {c['run']}")
            r = gate.run(c["run"], wt, pol.timeout_sec, pr.root, gate.port_env(pr, pid))
            checks.append({"name": c["name"], "run": c["run"], "ok": r["ok"], "sec": r["sec"]})
            say(f"    {'зелёная' if r['ok'] else 'КРАСНАЯ'}, {r['sec']} с")
            if not r["ok"]:
                bad.append(f"проверка «{c['name']}» красная на общем коде:\n{r['tail']}")
        if not trial and not bad:
            for tid in ids:
                cards.append(_card(pr, tid, plans[tid], wt, base, head, say, bad))
        if bad:
            raise Stop("пакет не прошёл проверку", "верните нужную карточку: mscli reopen T-…", bad)
        if trial:
            say("Пробная сборка зелёная. Папку убираю, ничего не подписано и не слито.")
            return pid
        manifest = {"kind": "pack", "id": pid, "base": base, "code": pr.code_hash(ref), "adopt": adopt,
                    "tasks": cards, "checks": checks, "at": now()}
        write_json(pr.home / "packs" / f"{pid}.json", manifest)
        with pr.state() as s:
            s["packs"][pid]["status"] = "ждёт подписи"
        pr.log("pack", pack=pid, tasks=ids)
        done = True
        return pid
    finally:
        if not done:
            _remove_worktree(pr, wt)
            git(pr.root, "branch", "-D", ref, ok=False)
            with pr.state() as s:
                s["packs"].pop(pid, None)


def _card(pr: Project, tid: str, plan: plan_mod.Plan, wt: Path, base: str, head: str, say, bad: list) -> dict:
    ref = pr.branch(tid)
    mine = gate.changes(pr.root, gate.base_of(pr, ref), ref)
    say(f"{tid}: проверяю заново на общем коде")
    ev = gate.verify(pr, tid, wt, base, head, plan, say, checks=False, only={c["path"] for c in mine})
    bad += [f"{tid}: {p}" for p in ev["problems"]]
    report, alive = show(pr.root, ref, f"{TASKS}/{tid}/report.md"), ev["alive"] or {}
    code = pr.code_hash(ref)
    fresh = [r for r in gate.reviews(pr, tid, ref) if r["code"] == code]
    return {"id": tid, "title": plan.title, "kind": plan.kind, "goal": plan.section("цель"),
            "head": rev(pr.root, ref), "agent": pr.read_state()["tasks"][tid].get("agent", ""),
            "files": len(mine), "add": sum(c["add"] for c in mine), "del": sum(c["del"] for c in mine),
            "criteria": [{"id": c["id"], "text": c["text"], "ok": c["ok"]} for c in ev["criteria"]],
            "revert": alive.get("revert"),
            "mutants": [sum(m["killed"] for m in alive.get("mutants", [])), len(alive.get("mutants", []))],
            "reviews": [{"by": r["reviewer"], "clean": r["clean_context"],
                         "minor": sum(f["severity"] == "minor" for f in r["findings"])} for r in fresh],
            "human_verdict": show(pr.root, ref, f"{TASKS}/{tid}/verdict.sig.json") is not None,
            "protected": [c["path"] for c in mine if match(c["path"], pr.policy.protected)],
            "old_tests": plan.old_tests,
            "said": _section(report, "Со слов агента, не проверено"), "risks": _section(report, "Не сделано и риски")}


def pack_card(m: dict) -> str:
    out = [f"Пакет {m['id']}" + (" (принять то, что уже слито мимо MSCLI)" if m["adopt"] else "")]
    out += [f"Проверка «{c['name']}» на общем коде: {'зелёная' if c['ok'] else 'КРАСНАЯ'}, {c['sec']} с" for c in m["checks"]]
    for t in m["tasks"]:
        out += ["", f"{t['id']}. {t['title']}   [{t['kind']}, файлов: {t['files']}, +{t['add']} -{t['del']}]", f"  Цель: {t['goal']}"]
        for c in t["criteria"]:
            out.append(f"  {c['id']}. {c['text']}: " + ("ПОСМОТРИТЕ САМИ" if c["ok"] is None else "проверено командой" if c["ok"] else "КРАСНОЕ"))
        if t["mutants"][1]:
            out.append(f"  Тесты живые: заметили {t['mutants'][0]} из {t['mutants'][1]} поломок" +
                       (", без кода карточки падают" if t["revert"] else ""))
        for r in t["reviews"]:
            out.append(f"  Скептик {r['by']}: замечаний, мешающих сдаче, нет; мелких {r['minor']}; " +
                       ("запущен MSCLI отдельно от автора" if r["clean"] else "принесён вручную, чистоту подтверждает только слово"))
        if t["human_verdict"]:
            out.append("  Спор со Скептиком решили вы")
        for name, key in (("ВНИМАНИЕ, защищённые файлы", "protected"), ("ВНИМАНИЕ, менялись старые тесты", "old_tests")):
            if t[key]:
                out.append(f"  {name}: {', '.join(t[key])}")
        for name, key in (("Со слов агента, не проверено", "said"), ("Не сделано и риски", "risks")):
            if t[key]:
                out.append(f"  {name}: " + t[key].replace("\n", "\n    "))
    return "\n".join(out)


def manifest_of(pr: Project, pid: str) -> dict:
    f = pr.home / "packs" / f"{pid}.json"
    if not f.exists():
        raise Stop(f"пакета {pid} нет или он уже принят", "mscli status")
    return json.loads(f.read_text("utf-8"))


def approve_pack(pr: Project, pid: str, phrase: str | None = None, say=print) -> None:
    m, wt, ref = manifest_of(pr, pid), pr.worktree(pid), pr.branch(pid)
    if not rev(pr.root, ref) or pr.code_hash(ref) != m["code"]:
        raise Stop(f"код {pid} изменился после проверки", "соберите пакет заново: mscli pack")
    for t in m["tasks"]:
        if rev(pr.root, pr.branch(t["id"])) != t["head"]:
            raise Stop(f"{t['id']} изменилась после сборки", "соберите пакет заново: mscli pack")
    if not ancestor(pr.root, pr.main_sha, m["base"]):
        discard(pr, pid)
        raise Stop(f"ветка {pr.main} ушла вперёд, пакет {pid} устарел, я его убрал", "соберите заново: mscli pack")
    if phrase is None:
        human()
        print("\n" + pack_card(m) + f"\n\nПосмотреть файлы: {wt}\n")
        phrase = ask_phrase(pr.key)
    seal(pr, wt, m, phrase)
    land(pr, pid, say)


def seal(pr: Project, wt, m: dict, phrase: str) -> None:
    path = f"{RELEASES}/{m['id']}.json"
    write_json(Path(wt) / path, {**m, "sig": sign.sign(phrase, pr.key, m)})
    commit(wt, f"{m['id']}: подписано человеком", path)


def land(pr: Project, pid: str, say=print) -> None:
    """Передвинуть главную ветку на подписанный пакет."""
    ref, m = pr.branch(pid), manifest_of(pr, pid)
    why = pr.signed_state(ref)
    if why:
        raise Stop(f"{pid}: {why}", f"mscli approve {pid}")
    move_main(pr, ref)
    leftovers = []
    for tid in [t["id"] for t in m["tasks"]]:
        if not _remove_worktree(pr, pr.worktree(tid)):
            leftovers.append(str(pr.worktree(tid)))
        git(pr.root, "branch", "-D", pr.branch(tid), ok=False)
        with pr.state() as st:
            st["tasks"][tid].update(status=DONE, scope=[], lease=0, session="")
    discard(pr, pid)
    pr.log("land", pack=pid, main=pr.main_sha)
    say(f"{pid} в ветке {pr.main}: {pr.main_sha[:8]}")
    if leftovers:
        say("Не смог удалить папки (открыты в другой программе), удалите сами: " + ", ".join(leftovers))


def move_main(pr: Project, ref: str) -> None:
    head = git(pr.root, "symbolic-ref", "-q", "HEAD", ok=False).strip()
    if head == pr.main_ref:
        git(pr.root, "merge", "--ff-only", "-q", ref)
    else:
        git(pr.root, "update-ref", pr.main_ref, rev(pr.root, ref), pr.main_sha)


def discard(pr: Project, pid: str) -> None:
    _remove_worktree(pr, pr.worktree(pid))
    git(pr.root, "branch", "-D", pr.branch(pid), ok=False)
    (pr.home / "packs" / f"{pid}.json").unlink(missing_ok=True)
    with pr.state() as st:
        st["packs"].pop(pid, None)


def pause(pr: Project, minutes: int, why: str, phrase: str | None = None) -> None:
    """Аварийный выход: подписанная человеком пауза, а не выключатель, который потом забудут."""
    if not 1 <= minutes <= 120:
        raise Stop("пауза бывает от 1 до 120 минут")
    if phrase is None:
        human()
        print(f"Сторож и хуки замолчат на {minutes} мин. Всё, что попадёт в {pr.main} за это время, "
              "останется без подписи, и status это покажет.")
        phrase = ask_phrase(pr.key)
    data = {"kind": "pause", "until": int(time.time() + minutes * 60), "why": why}
    write_json(pr.home / "pause.json", {**data, "sig": sign.sign(phrase, pr.key, data)})
    pr.log("pause", minutes=minutes, why=why)


# --- что дальше -------------------------------------------------------------------------------

def next_step(pr: Project, tid: str, t: dict) -> str:
    ref = pr.branch(tid)
    if t["status"] == PLAN:
        p, bad = read_plan(pr, tid)
        if bad:
            return f"агент: дописать план ({len(bad)} замечаний, покажет mscli plan {tid})"
        if gate.plan_problem(pr, tid, ref, p):
            return f"ВЫ: mscli approve {tid}"
        return f"агент: mscli start {tid} --agent …"
    if t["status"] == STUCK:
        return f"ВЫ: решить вопрос. Агент остановился: {t['why']}"
    if t["status"] == READY:
        return "агент: mscli pack"
    ev = evidence_problem(pr, tid, ref)
    if ev:
        return f"агент: дописать код, commit, mscli verify {tid} ({ev})"
    plan = gate.load_plan(pr, tid, ref)
    rv = gate.review_problem(pr, tid, ref, plan)
    if rv:
        n, _ = _round(pr, tid, ref)
        if n > pr.policy.review["max_rounds"]:
            return f"ВЫ: решить спор со Скептиком, mscli approve {tid} --verdict"
        return f"агент: mscli review {tid} --with claude или codex ({rv})"
    return f"агент: отчёт и mscli submit {tid}"


def status(pr: Project) -> str:
    st, out = pr.read_state(), []
    why = pr.signed_state(pr.main_ref)
    out.append(f"Главная ветка {pr.main} {pr.main_sha[:8]}: " + ("подписана" if not why else f"БЕЗ ПОДПИСИ, {why}"))
    if why:
        out.append("  ВЫ: проверить, что туда попало, затем mscli pack --adopt и mscli approve P-…")
    p = pr.paused()
    if p:
        out.append(f"ПАУЗА ещё {int((p['until'] - time.time()) / 60) + 1} мин: {p['why']}")
    pp = passport_problem(pr)
    if pp:
        out.append(f"Паспорт проекта: {pp}")
    top = gate.code_ceiling(pr)
    if top:
        out.append(f"Кода в проекте: {gate.code_lines(pr, pr.main_ref)} строк из {top}")
    active = {k: v for k, v in st["tasks"].items() if v["status"] in ACTIVE}
    for tid, t in active.items():
        who = f", {t['agent']}" if t.get("agent") else ""
        lease = ""
        if t["status"] == WORK:
            left = int((t["lease"] - time.time()) / 60)
            lease = f", аренда ещё {left} мин" if left > 0 else ", аренда истекла, можно перехватить"
        out += ["", f"{tid}. {t['title']}   [{t['status']}{who}{lease}]", f"  Дальше {next_step(pr, tid, t)}"]
    for pid, d in st["packs"].items():
        out += ["", f"{pid}: {d['status']} ({', '.join(d['tasks']) or 'приём чужих коммитов'})"]
        if d["status"] == "ждёт подписи":
            out.append(f"  Дальше ВЫ: mscli approve {pid}")
    if not active and not st["packs"]:
        out += ["", "Открытых карточек нет. Новая: mscli new \"Что сделать\""]
    return "\n".join(out)


def brief(pr: Project, tid: str, role: str = "") -> str:
    """Готовый текст для вставки агенту: роль, границы, что изменили соседи."""
    t = pr.task(tid)
    role = role or ("architect" if t["status"] == PLAN else "implementer")
    if role not in ("architect", "implementer", "integrator"):
        raise Stop(f"роли «{role}» нет", "роли: architect, implementer, integrator (Скептика зовёт mscli review)")
    out = [f"Задача {tid}: {t['title']}", f"Папка: {pr.worktree(tid)}", f"План: {TASKS}/{tid}/plan.md",
           f"Сейчас: {t['status']}. Дальше {next_step(pr, tid, t)}", "",
           show(pr.root, pr.main_ref, f"docs/roles/{role}.md") or ""]
    said = pr.folder(tid) / "answers.md"
    if said.exists():
        out += ["Что ответил человек:", said.read_text("utf-8"), "Если ответ меняет план, поправь план и попроси подписать снова.", ""]
    near = []
    for other, d in pr.read_state()["tasks"].items():
        if other != tid and d["status"] in (WORK, READY, STUCK):
            f = pr.folder(other) / "plan.md"
            p = plan_mod.parse(f.read_text("utf-8")) if f.exists() else None
            near.append(f"- {other} ({d['status']}) меняет {', '.join(d['scope'])}. Цель: {p.section('цель') if p else d['title']}"
                        + (f" Общий стык: {p.section('общий стык')}" if p and p.section("общий стык").lower() not in plan_mod.NO else ""))
    base = gate.base_of(pr, pr.branch(tid)) if rev(pr.root, pr.branch(tid)) else pr.main_sha
    for name in git(pr.root, "diff", "--name-only", "--diff-filter=A", base, pr.main_ref, "--", RELEASES).split():
        for c in json.loads(show(pr.root, pr.main_ref, name) or "{}").get("tasks", []):
            near.append(f"- {c['id']} уже принята после начала этой карточки: {c['goal']}")
    out += ["Соседи:", *(near or ["- никого"])]
    hand = pr.worktree(tid) / ".agent-context" / "HANDOFF.md"
    if hand.exists():
        out += ["", "Передача от прошлого агента (это заметки, проверь их):", hand.read_text("utf-8", "replace")]
    return "\n".join(out)
