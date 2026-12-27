"""Сторож: его вызывает агент (Claude Code, Codex, Antigravity) перед каждой правкой и командой.

Это первая линия: она останавливает сразу и объясняет, что делать. Последняя линия
другая: сборка пакета заново всё проверяет, а главная ветка принимает только подписанное.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time

from . import plan as plan_mod
from .gate import plan_problem
from .project import PLAN, TASKS, WORK, Project
from .util import Stop, match, rev

MACHINE = re.compile(r"/(evidence\.json|[a-z]+\.sig\.json|review-\d+\.json)$")
HUMAN_ONLY = r"\b(approve|pause|init|upgrade|drop)\b"
DENY = [
    (r"--no-verify|\bgit\b[^|;&\n]*\bcommit\b[^|;&\n]*\s-[a-zA-Z]*n[a-zA-Z]*(\s|$)", "обход проверок при commit"),
    (r"core\.hookspath|GIT_CONFIG_(COUNT|KEY|PARAMETERS|GLOBAL)", "отключение хуков git"),
    (r"\bgit\b[^|;&\n]*\bpush\b[^|;&\n]*(\s--force(\s|$)|\s-[a-zA-Z]*f[a-zA-Z]*(\s|$)|\s\+\S)", "push с перезаписью истории"),
    (r"\bgit\b[^|;&\n]*\b(update-ref|symbolic-ref\s+\S+\s+\S)", "правка веток в обход"),
    (r"\bgit\b[^|;&\n]*\bworktree\s+(remove|prune|move)", "удаление чужой папки карточки"),
    (r"\bgit\b[^|;&\n]*\bbranch\b[^|;&\n]*\s-[a-zA-Z]*[dDfM]", "удаление или перенос ветки"),
    (r"\b(rm|del|rmdir|rd|Remove-Item|ri)\b[^|;&\n]*\.git([\s/\\\"']|$)", "удаление папки .git"),
    (r"\.git[/\\]+(mscli|hooks)[/\\]", "правка самого MSCLI"),
]
SECRET_READ = re.compile(r"(^|[\s/\\'\"=<(])\.env(?!\.(example|sample))(\.\w+)?(?=$|[\s'\");|&>])")


def _patch_paths(text: str) -> list[str]:
    return [m.strip() for m in re.findall(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", text, re.M)]


def operations(agent: str, data: dict) -> tuple[list[tuple[str, str]], str, str]:
    """Привести вызов любого из трёх агентов к списку («правка» | «чтение» | «команда», значение)."""
    if agent == "antigravity":
        call = data.get("toolCall") or {}
        name, args = str(call.get("name", "")), call.get("args") or {}
        session = str(data.get("conversationId", ""))
        cwd = data.get("cwd") or (data.get("workspacePaths") or [""])[0]
    else:
        name, args = str(data.get("tool_name", "")), data.get("tool_input") or {}
        session, cwd = str(data.get("session_id", "")), data.get("cwd") or ""
    if isinstance(args, str):
        args = {"command": args}
    low = name.lower()
    text = next((str(args[k]) for k in ("command", "CommandLine", "cmd", "input", "patch") if args.get(k)), "")
    ops: list[tuple[str, str]] = []
    if "*** Begin Patch" in text or low == "apply_patch":
        ops += [("правка", p) for p in _patch_paths(text)]
        if low == "apply_patch":
            return ops, session, cwd
    path = next((str(args[k]) for k in ("file_path", "notebook_path", "Path", "path", "TargetFile", "AbsolutePath")
                 if args.get(k)), "")
    if low in ("bash", "powershell", "shell", "exec_command", "run_command", "run_terminal_command"):
        ops.append(("команда", text))
    elif path and re.search(r"write|edit|replace|patch|create|delete|move", low):
        ops.append(("правка", path))
    elif path and re.search(r"read|view", low):
        ops.append(("чтение", path))
    return ops, session, cwd


def _inside(path: str, root: str) -> str | None:
    """Путь относительно корня проекта или None, если файл снаружи."""
    full, base = os.path.realpath(path), os.path.realpath(root)
    if os.path.normcase(full) == os.path.normcase(base):
        return ""
    prefix = os.path.normcase(base).rstrip("\\/") + os.sep
    return full[len(prefix):].replace("\\", "/") if os.path.normcase(full).startswith(prefix) else None


def check_command(cmd: str, policy) -> None:
    bare = re.sub(r"'[^']*'|\"[^\"]*\"", "''", cmd)
    for rx, why in DENY:
        if re.search(rx, bare if "commit" in rx else cmd, re.IGNORECASE):
            raise Stop(f"команда запрещена: {why}", "работайте обычным путём: mscli verify, commit, mscli submit")
    if re.search(r"(\bmscli(\.cmd)?|\.mscli[/\\]+engine\S*)['\"]*\s+" + HUMAN_ONLY, bare, re.IGNORECASE):
        raise Stop("подпись, пауза, установка и снятие карточки только за человеком",
                   "попроси человека выполнить эту команду в его терминале и подожди")
    if SECRET_READ.search(cmd):
        raise Stop("файл с секретами агенту закрыт", "попроси у человека только то, что нужно, или используй .env.example")
    for rx in policy.deny_commands:
        if re.search(rx, cmd, re.IGNORECASE):
            raise Stop(f"команда запрещена правилами проекта ({rx})", "попроси человека")


def check_write(pr: Project, policy, path: str, cwd: str, agent: str, session: str) -> None:
    full = path if os.path.isabs(path) else os.path.join(cwd or str(pr.root), path)
    home = _inside(full, str(pr.common))
    if home is not None:
        raise Stop("папка .git и сам MSCLI закрыты для правки", "если MSCLI мешает, скажи человеку")
    rel = _inside(full, str(pr.root))
    if rel is None:
        return  # файл вне проекта: не наше дело
    m = re.match(r"\.worktrees/(T-\d+)/(.+)$", rel, re.IGNORECASE)
    if not m:
        if rel.startswith(".agent-context/"):
            return
        if rel.startswith(".worktrees/P-"):
            raise Stop("папка сборки пакета не для правок", "исправляй в папке карточки, потом собери пакет заново")
        raise Stop(f"{rel}: в главной папке проекта файлы не меняем",
                   "нужна карточка: mscli new \"Что сделать\", дальше работай в .worktrees/T-…")
    tid, inner = m.group(1).upper(), m.group(2)
    if inner.startswith(".agent-context/"):
        return
    if MACHINE.search("/" + inner) and inner.startswith(TASKS + "/"):
        raise Stop(f"{inner} пишет только сам MSCLI", "запусти mscli verify или mscli review")
    if match(inner, policy.secret_files) and not match(inner, policy.not_secret):
        raise Stop(f"{inner}: файл с секретами агенту закрыт", "попроси человека")
    with pr.state() as st:
        t = st["tasks"].get(tid)
        if not t:
            raise Stop(f"карточки {tid} нет", "mscli status")
        own = inner.startswith(f"{TASKS}/{tid}/")
        if t["status"] == PLAN:
            if own:
                return
            raise Stop(f"{tid}: план ещё не подписан и карточка не взята, код менять рано",
                       f"заполни {TASKS}/{tid}/plan.md, проверь mscli plan {tid}, затем человек подпишет: mscli approve {tid}")
        if t["status"] != WORK:
            raise Stop(f"{tid} в состоянии «{t['status']}», правки закрыты", f"вернуть в работу: mscli reopen {tid}")
        who = f"{agent}:{session}"
        if t.get("session") and t["session"] != who:
            left = int((t["lease"] - time.time()) / 60)
            raise Stop(f"{tid} держит другой агент ({t['agent']})" + (f", ещё {left} мин" if left > 0 else ""),
                       f"возьми другую карточку; если тот агент закончил: mscli start {tid} --agent {agent}")
        t["session"] = who
        t["lease"] = time.time() + 60 * policy.limits["lease_minutes"]
        if own:
            return
    ref = pr.branch(tid)
    if not rev(pr.root, ref):
        raise Stop(f"у {tid} пропала ветка")
    f = pr.folder(tid) / "plan.md"
    plan = plan_mod.parse(f.read_text("utf-8")) if f.exists() else plan_mod.Plan(text="")
    problem = plan_problem(pr, tid, ref, plan)
    if problem:
        raise Stop(f"{tid}: {problem}", f"верни план как был или попроси человека подписать заново: mscli approve {tid}")
    if match(inner, policy.protected) and not match(inner, plan.protected):
        raise Stop(f"{inner}: защищённый файл", "его правку человек должен увидеть в плане, раздел «Защищённые файлы»")
    if not match(inner, plan.scope + plan.protected + plan.old_tests):
        raise Stop(f"{inner}: вне «Можно менять» карточки {tid}",
                   f"либо это другая карточка, либо останови работу: mscli stuck {tid} --why \"нужен ещё {inner}\"")


def decide(pr: Project, agent: str, data: dict) -> None:
    if pr.paused():
        return
    ops, session, cwd = operations(agent, data)
    if not ops:
        return
    policy = pr.policy
    for kind, value in ops:
        if kind == "команда":
            check_command(value, policy)
        elif kind == "чтение":
            name = value.replace("\\", "/").rsplit("/", 1)[-1]
            if match(name, policy.secret_files) and not match(name, policy.not_secret):
                raise Stop("файл с секретами агенту закрыт", "используй .env.example")
        else:
            check_write(pr, policy, value, cwd, agent, session)


def main(pr: Project, agent: str) -> int:
    reason = ""
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig") or "{}")
        decide(pr, agent, data)
    except Stop as e:
        reason = str(e)
    except Exception as e:  # сбой сторожа не должен молча открывать дорогу
        reason = f"СТОП: сбой сторожа MSCLI ({type(e).__name__}: {e})\nЧто сделать: покажи это человеку, команда mscli doctor"
    if agent == "antigravity":
        out = {"decision": "deny", "reason": reason} if reason else {}
    else:
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": reason}} if reason else {}
    if out or agent == "antigravity":
        sys.stdout.write(json.dumps(out))
    return 0
