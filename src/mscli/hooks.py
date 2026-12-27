"""Хуки git: commit вне карточки, сдвиг главной ветки без подписи, push неподписанного."""

from __future__ import annotations

import re
import sys
import time

from . import plan as plan_mod
from . import scan
from .gate import plan_problem
from .project import PLAN, TASKS, WORK, Project, ancestor
from .util import Stop, git, match, rev

ZERO = re.compile(r"^0+$")


def pre_commit(pr: Project) -> None:
    if pr.paused():
        return
    branch = git(".", "symbolic-ref", "--short", "-q", "HEAD", ok=False, keep_env=True).strip()
    pol = pr.policy
    if branch == pr.main:
        raise Stop(f"в ветку {pr.main} напрямую не сохраняем",
                   "заведите карточку: mscli new \"Что сделать\"")
    m = re.match(r"task/(T-\d+)$", branch)
    if branch.startswith("pack/"):
        raise Stop("ветку пакета собирает только MSCLI", "правьте в карточке и соберите пакет заново")
    if not m:
        if not branch or pol.other_branches == "allow":
            return
        raise Stop(f"ветка {branch} не принадлежит карточке", "работайте в папке карточки: mscli new \"Что сделать\"")
    tid = m.group(1)
    names = [f for f in git(".", "diff", "--cached", "--name-only", "--no-renames", "-z", "HEAD",
                            keep_env=True).split("\0") if f]
    if rev(".", "MERGE_HEAD"):  # при подтягивании главной ветки смотрим только на свои правки
        theirs = set(git(".", "diff", "--cached", "--name-only", "--no-renames", "-z", "MERGE_HEAD",
                         keep_env=True).split("\0"))
        names = [f for f in names if f in theirs]
    code = [f for f in names if not f.startswith(f"{TASKS}/{tid}/")]
    t = pr.task(tid)
    if code and t["status"] == PLAN:
        raise Stop(f"{tid}: код до подписи плана", f"человек подписывает план: mscli approve {tid}, затем mscli start {tid}",
                   code[:10])
    if code and t["status"] != WORK:
        raise Stop(f"{tid} в состоянии «{t['status']}»", f"mscli reopen {tid}")
    if code:
        plan = plan_mod.parse(git(".", "show", f":{TASKS}/{tid}/plan.md", keep_env=True))
        problem = plan_problem(pr, tid, pr.branch(tid), plan)
        if problem:
            raise Stop(f"{tid}: {problem}", f"mscli approve {tid}")
        allowed = plan.scope + plan.protected + plan.old_tests
        out = [f for f in code if not match(f, allowed)]
        out += [f"{f} (защищён)" for f in code if match(f, pol.protected) and not match(f, plan.protected)]
        if out:
            raise Stop(f"{tid}: файлы вне подписанного плана",
                       f"уберите их (git restore --staged …) или остановитесь: mscli stuck {tid} --why \"…\"", out[:10])
    bad = [f"{f}: файл с секретами" for f in names if match(f, pol.secret_files) and not match(f, pol.not_secret)]
    for f in names:
        diff = git(".", "diff", "--cached", "-U0", "HEAD", "--", f, keep_env=True)
        added = "\n".join(x[1:] for x in diff.splitlines() if x.startswith("+") and not x.startswith("+++"))
        bad += [f"{f}: {name}" for name in scan.secrets(added)]
    if bad:
        raise Stop("в commit попал секрет", "уберите его и замените ключ, если он настоящий", bad)
    with pr.state() as st:
        if st["tasks"][tid]["status"] == WORK:
            st["tasks"][tid]["lease"] = time.time() + 60 * pol.limits["lease_minutes"]


def check_main(pr: Project, old: str, new: str) -> None:
    """Можно ли передвинуть главную ветку на этот коммит."""
    if ZERO.match(new):
        raise Stop(f"удалять ветку {pr.main} нельзя")
    if old and not ZERO.match(old) and old != new and not ancestor(pr.root, old, new):
        raise Stop(f"ветку {pr.main} нельзя откатить или переписать",
                   "нужен откат кода: заведите карточку с git revert")
    why = pr.signed_state(new)
    if why:
        raise Stop(f"в {pr.main} попадает только то, что подписал человек: {why}",
                   "mscli pack, затем человек: mscli approve P-…. Для уже слитого на GitHub: mscli pack --adopt --from origin/" + pr.main)


def reference_transaction(pr: Project, phase: str, lines: str) -> None:
    if phase != "prepared" or pr.paused():
        return
    for line in lines.splitlines():
        old, new, ref = (line.split(" ", 2) + ["", ""])[:3]
        if ref == pr.main_ref:
            now = rev(pr.root, pr.main_ref)
            if now and now != new:
                check_main(pr, now, new)


def pre_push(pr: Project, lines: str) -> None:
    if pr.paused():
        return
    for line in lines.splitlines():
        _, local, remote_ref, remote = (line.split() + [""] * 4)[:4]
        if remote_ref == pr.main_ref:
            check_main(pr, remote if rev(pr.root, remote) else "", local)
            if remote and not ZERO.match(remote) and not rev(pr.root, remote):
                raise Stop("на GitHub есть коммиты, которых здесь нет", "сначала git fetch")


def main(pr: Project, name: str, args: list[str]) -> int:
    try:
        if name == "pre-commit":
            pre_commit(pr)
        elif name == "reference-transaction":
            reference_transaction(pr, args[0] if args else "", sys.stdin.read())
        elif name == "pre-push":
            pre_push(pr, sys.stdin.read())
    except Stop as e:
        print(f"\n[MSCLI] {e}\n", file=sys.stderr)
        return 1
    return 0
