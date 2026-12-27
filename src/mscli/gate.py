"""Проверки карточки. Команды запускает сам MSCLI, слову агента «тесты зелёные» он не верит."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import plan as plan_mod
from . import scan, sign
from .project import DONE, TASKS, Project, now
from .util import Stop, clean_env, git, match, norm, read_json, sha, show, write_json


# --- запуск команд ---------------------------------------------------------------

def run(command: str, cwd, timeout: int, root=None, extra_env=None, stdin: str | None = None) -> dict:
    """Запустить команду оболочки. {python} и {root} подставляются."""
    cmd = command.replace("{python}", f'"{sys.executable}"').replace("{root}", str(root or cwd))
    env = clean_env(PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", **(extra_env or {}))
    started = time.time()
    flags = {"start_new_session": True} if os.name != "nt" else {}
    p = subprocess.Popen(cmd, shell=True, cwd=str(cwd), env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                         **flags)
    timed_out = False
    try:
        out, _ = p.communicate(stdin.encode("utf-8") if stdin is not None else None, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        else:
            os.killpg(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
    text = out.decode("utf-8", "replace")
    return {"run": command, "ok": p.returncode == 0 and not timed_out, "code": p.returncode,
            "timeout": timed_out, "sec": round(time.time() - started, 1), "output": text,
            "tail": scan.mask("\n".join(text.strip().splitlines()[-12:]))[-1500:]}


# --- что изменилось ----------------------------------------------------------------

def base_of(pr: Project, ref: str) -> str:
    return git(pr.root, "merge-base", pr.main_ref, ref).strip()


def changes(repo, base: str, ref: str) -> list[dict]:
    """Изменённые файлы: статус, добавлено, удалено. Бумаги карточек не считаются."""
    raw = git(repo, "diff", "--no-renames", "--name-status", "-z", base, ref).split("\0")
    status = {raw[i + 1]: raw[i][:1] for i in range(0, len(raw) - 1, 2)}
    out = []
    for row in git(repo, "diff", "--no-renames", "--numstat", "-z", base, ref).split("\0"):
        if not row:
            continue
        add, rem, path = row.split("\t", 2)
        if path.startswith(TASKS + "/"):
            continue
        out.append({"path": path, "status": status.get(path, "M"),
                    "add": 0 if add == "-" else int(add), "del": 0 if rem == "-" else int(rem)})
    return out


def added_lines(repo, base: str, ref: str, path: str) -> dict[int, str]:
    """Номера и текст строк, которые появились в новой версии файла."""
    out, n = {}, 0
    for line in git(repo, "diff", "--no-renames", "-U0", base, ref, "--", path).splitlines():
        m = re.match(r"^@@ -\S+ \+(\d+)", line)
        if m:
            n = int(m.group(1))
        elif line.startswith("+") and not line.startswith("+++"):
            out[n] = line[1:]
            n += 1
    return out


def load_plan(pr: Project, tid: str, ref: str) -> plan_mod.Plan:
    text = show(pr.root, ref, f"{TASKS}/{tid}/plan.md")
    if text is None:
        raise Stop(f"в ветке нет плана {TASKS}/{tid}/plan.md")
    return plan_mod.parse(text)


def plan_problem(pr: Project, tid: str, ref: str, plan: plan_mod.Plan) -> str:
    """Подписан ли именно этот текст плана."""
    if plan.kind == plan_mod.SMALL:
        return ""
    raw = show(pr.root, ref, f"{TASKS}/{tid}/plan.sig.json")
    if raw is None:
        return "план не подписан"
    data = json.loads(raw)
    sig = data.pop("sig", "")
    if data.get("task") != tid or not sign.verify(pr.key, data, sig):
        return "подпись плана неверна"
    if data.get("plan") != sha(plan.text):
        return "план изменён после подписи, подпись сгорела"
    return ""


CODE_FILES = [f"*.{x}" for x in ("py js ts tsx jsx mjs vue svelte cs java kt go rs c h cpp hpp rb php swift dart sql "
                                 "ps1 sh bat html css scss").split()]


def count_lines(repo, ref: str, pol) -> int:
    """Сколько строк кода в проекте. Тесты, документы и сам MSCLI не считаются."""
    out = git(repo, "grep", "-Icz", "", ref, "--", *CODE_FILES, ok=False)
    n = 0
    for row in out.splitlines():
        name, _, count = row.partition("\0")
        path = name.partition(":")[2]
        if count.isdigit() and not match(path, [".mscli/**", *pol.tests, *pol.docs]):
            n += int(count)
    return n


def code_lines(pr: Project, ref: str) -> int:
    return count_lines(pr.root, ref, pr.policy)


def code_ceiling(pr: Project, plan: plan_mod.Plan | None = None) -> int:
    """Потолок кода: из настроек или из подписанных планов, где человек его поднял. 0: потолка нет."""
    base = pr.policy.limits.get("code_lines", 0)
    if not base:
        return 0
    raised = git(pr.root, "grep", "-hiE", "^Потолок кода:", pr.main_ref, "--", TASKS, ok=False)
    nums = [int(re.sub(r"\D", "", x) or 0) for x in raised.splitlines()]
    return max(base, plan.max_code if plan else 0, *nums, 0)


def diff_problems(pr: Project, tid: str, ref: str, plan: plan_mod.Plan) -> list[str]:
    """Границы: чужие файлы, старые тесты, секреты, двойники, размер."""
    pol, base = pr.policy, base_of(pr, ref)
    ch, bad = changes(pr.root, base, ref), []
    allowed = plan.scope + plan.protected + plan.old_tests
    for c in ch:
        path = c["path"]
        if not match(path, allowed):
            bad.append(f"{path}: вне «Можно менять»")
        if match(path, pol.protected) and not match(path, plan.protected):
            bad.append(f"{path}: защищённый файл, в подписанном плане его нет")
        if match(path, pol.tests) and c["status"] != "A" and (c["del"] or c["status"] == "D") \
                and not match(path, plan.old_tests):
            bad.append(f"{path}: в старом тесте удалены или заменены строки ({c['del']}), а в плане нет «Меняю старые тесты»")
        if c["status"] == "A" and scan.junk_name(path) and path not in allowed:
            bad.append(f"{path}: похоже на копию файла (final, v2, copy). Правьте исходный файл")
        if match(path, pol.secret_files) and not match(path, pol.not_secret) and c["status"] != "D":
            bad.append(f"{path}: файл с секретами нельзя класть в git")
        if c["status"] != "D":
            for name in scan.secrets("\n".join(added_lines(pr.root, base, ref, path).values())):
                bad.append(f"{path}: в добавленных строках {name}")
        if plan.kind == plan_mod.DOCS and not match(path, pol.docs) and not match(path, plan.protected):
            bad.append(f"{path}: это не документ, а тип карточки «документы»")
    lim = pol.limits
    lines = sum(c["add"] + c["del"] for c in ch)
    max_l, max_f = (lim["small_lines"], lim["small_files"]) if plan.kind == plan_mod.SMALL else \
        (plan.max_lines or lim["lines"], plan.max_files or lim["files"])
    if plan.kind != plan_mod.DOCS and lines > max_l:
        bad.append(f"изменено {lines} строк при пределе {max_l}: разрежьте карточку или впишите «Предел строк» в план")
    if len(ch) > max_f:
        bad.append(f"изменено {len(ch)} файлов при пределе {max_f}: разрежьте карточку или впишите «Предел файлов» в план")
    ceiling = code_ceiling(pr, plan)
    if ceiling and plan.kind != plan_mod.DOCS and sum(c["add"] - c["del"] for c in ch) > 0:
        total = code_lines(pr, ref)
        if total > ceiling and total > code_lines(pr, pr.main_ref):
            bad.append(f"в проекте стало {total} строк кода при потолке {ceiling}: возьмите готовое или уберите лишнее. "
                       "Если код правда нужен, впишите в план «Потолок кода: …», человек решит при подписи")
    if any(c["path"] == "AGENTS.md" and c["status"] != "D" for c in ch):
        bad += rules_problems(show(pr.root, ref, "AGENTS.md") or "")
    return bad


def rules_problems(text: str) -> list[str]:
    """AGENTS.md должен оставаться коротким: длинные правила не исполняются лучше, а стоят дороже."""
    m = re.search(r"<!-- mscli:start -->(.*?)<!-- mscli:end -->", text, re.S)
    body = m.group(1) if m else text
    n = len(re.findall(r"^\d+\. ", body, re.M))
    bad = []
    if not 5 <= n <= 16:
        bad.append(f"AGENTS.md: правил {n}, а нужно от 5 до 16. Остальное вынесите в docs/checklists")
    if len(body.splitlines()) > 100:
        bad.append(f"AGENTS.md: {len(body.splitlines())} строк, предел 100")
    return bad


# --- доказательство, что тесты живые ---------------------------------------------

_SWAPS = [(r"==", "!="), (r"!=", "=="), (r"<=", ">"), (r">=", "<"), (r"(?<![<\-=])<(?![<=])", ">="),
          (r"(?<![>\-=])>(?![>=])", "<="), (r"\bTrue\b", "False"), (r"\bFalse\b", "True"),
          (r"\btrue\b", "false"), (r"\bfalse\b", "true"), (r"\band\b", "or"), (r"\bor\b", "and"),
          (r"&&", "||"), (r"\|\|", "&&"), (r"\bnot (?=\w)", ""), (r" \+ ", " - "), (r" - ", " + "),
          (r" \* ", " / "), (r" / ", " * "), (r"\+=", "-="), (r"-=", "+=")]
_STRINGS = re.compile(r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')")


def mutants_of(line: str) -> list[str]:
    """Варианты поломки одной строки. Строковые константы и комментарии не трогаем."""
    if re.match(r"^\s*(#|//|\*|/\*|--|import |from |@|\"\"\"|''')", line) or not line.strip():
        return []
    masked = _STRINGS.sub(lambda m: "\0" * len(m.group()), line)
    cut = re.search(r"\s#\s|\s//\s", masked)
    limit, out = (cut.start() if cut else len(line)), []
    for rx, new in _SWAPS:
        m = re.search(rx, masked[:limit])
        if m:
            out.append(line[:m.start()] + new + line[m.end():])
    m = re.search(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])", masked[:limit])
    if m:
        num = m.group()
        out.append(line[:m.start()] + (str(int(num) + 1) if num.isdigit() else str(float(num) * 2 + 1)) + line[m.end():])
    m = re.match(r"^(\s*return\s+)(?!None\b)(\S.*?)(;?)\s*$", line[:limit])
    if m and not out:
        out.append(m.group(1) + ("None" if not m.group(3) else "null") + m.group(3))
    return out


def _valid(path: str, text: str) -> bool:
    """Поломка должна менять смысл, а не ломать синтаксис: иначе тест падает сам собой."""
    if path.endswith((".py", ".pyw")):
        try:
            compile(text, path, "exec")
        except (SyntaxError, ValueError):
            return False
    if path.endswith(".json"):
        try:
            json.loads(text)
        except ValueError:
            return False
    return True


def code_files(pr: Project, base: str, ref: str, only=None) -> list[dict]:
    pol = pr.policy
    return [c for c in changes(pr.root, base, ref)
            if (only is None or c["path"] in only) and not match(c["path"], pol.tests) and not match(c["path"], pol.docs)]


def pick_mutants(pr: Project, tid: str, base: str, ref: str, only=None) -> list[dict]:
    """Поломки только в строках этой карточки. Выбор зависит от кода, а не от желания агента."""
    pools = []
    for c in code_files(pr, base, ref, only):
        if c["status"] == "D":
            continue
        text = show(pr.root, ref, c["path"]) or ""
        rows, pool = text.split("\n"), []
        for n, line in added_lines(pr.root, base, ref, c["path"]).items():
            for new in mutants_of(line.rstrip("\r")):
                rows2 = rows[:n - 1] + [new] + rows[n:]
                if _valid(c["path"], "\n".join(rows2)):
                    pool.append({"file": c["path"], "line": n, "old": line.strip(), "new": new.strip(), "row": new})
        pool.sort(key=lambda m: sha(f"{tid}{m['file']}{m['line']}{m['row']}"))
        if pool:
            pools.append(pool)
    own = show(pr.root, ref, f"{TASKS}/{tid}/mutations.json")
    out = []
    while pools and len(out) < pr.policy.mutation["count"]:
        for pool in list(pools):
            out.append(pool.pop(0))
            if not pool:
                pools.remove(pool)
            if len(out) >= pr.policy.mutation["count"]:
                break
    if own and not out:  # поломки агента нужны, только когда автоматических не нашлось
        for m in json.loads(own):
            text = show(pr.root, ref, m["file"]) or ""
            if text.count(m["old"]) == 1 and m["old"] != m["new"] and _valid(m["file"], text.replace(m["old"], m["new"])):
                n = text[:text.index(m["old"])].count("\n") + 1
                if any(k in added_lines(pr.root, base, ref, m["file"]) for k in range(n, n + m["old"].count("\n") + 1)):
                    out.append({"file": m["file"], "line": n, "old": m["old"], "new": m["new"], "swap": True})
    return out


class Broken:
    """Временно испортить файлы в папке карточки и гарантированно вернуть как было."""

    def __init__(self, pr: Project, wt: Path):
        self.pr, self.wt, self.saved, self.step = pr, wt, {}, 0
        self.marker = pr.home / f"broken-{wt.name}.json"

    def set(self, path: str, data: bytes | None):
        f = self.wt / path
        if path not in self.saved:
            self.saved[path] = (f.read_bytes(), f.stat()) if f.exists() else (None, None)
            write_json(self.marker, {"worktree": str(self.wt), "files": list(self.saved)})
        if data is None:
            f.unlink(missing_ok=True)
        else:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
            # Разное время файла, чтобы Python не взял старый .pyc той же длины.
            self.step += 10
            os.utime(f, (time.time() + self.step, time.time() + self.step))

    def restore(self):
        for path, (data, st) in self.saved.items():
            f = self.wt / path
            if data is None:
                f.unlink(missing_ok=True)
            else:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(data)
                os.utime(f, (st.st_atime, st.st_mtime))
        self.saved.clear()
        self.marker.unlink(missing_ok=True)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.restore()


def recover(pr: Project) -> None:
    """Если проверку прервали посреди поломки, вернуть файлы из git."""
    for marker in pr.home.glob("broken-*.json"):
        if time.time() - marker.stat().st_mtime < pr.policy.timeout_sec + 60:
            continue
        data = read_json(marker)
        if data and Path(data["worktree"]).exists():
            for f in data["files"]:
                git(data["worktree"], "checkout", "--", f, ok=False)
        marker.unlink(missing_ok=True)


def alive(pr: Project, tid: str, plan: plan_mod.Plan, wt: Path, base: str, ref: str, env: dict, say,
          only=None) -> dict:
    """Откат кода и поломки: тесты обязаны это заметить."""
    pol, res = pr.policy, {"revert": None, "mutants": [], "problems": []}
    files = code_files(pr, base, ref, only)
    if not files:
        if plan.kind == plan_mod.CODE:
            res["problems"].append("тип «код», а изменены только тесты и документы. Поставьте верный тип")
        return res
    runs = list(dict.fromkeys(c.run for c in plan.criteria if c.run))

    def fails() -> tuple[bool, bool]:
        """(упал ли хоть один, было ли зависание)"""
        for cmd in runs:
            r = run(cmd, wt, pol.timeout_sec, pr.root, env)
            if r["timeout"]:
                return False, True
            if not r["ok"]:
                return True, False
        return False, False

    if plan.kind == plan_mod.CODE:
        say("  откат: убираю код карточки, тесты обязаны упасть")
        with Broken(pr, wt) as b:
            for c in files:
                old = subprocess.run(["git", "show", f"{base}:{c['path']}"], cwd=wt, env=clean_env(),
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                b.set(c["path"], None if c["status"] == "A" else old.stdout)
            bad, _ = fails()
        res["revert"] = bad
        if not bad:
            res["problems"].append(
                "без кода этой карточки проверки K всё равно зелёные: тесты её не проверяют "
                "(или запускают код не из папки карточки, а из главной)")
            return res
    mutants = pick_mutants(pr, tid, base, ref, only)
    if not mutants:
        res["problems"].append(f"не нашёл, что сломать для проверки тестов: опишите 1–3 поломки в {TASKS}/{tid}/mutations.json "
                               '([{"file": "...", "old": "...", "new": "..."}])')
        return res
    killed = 0
    for i, m in enumerate(mutants, 1):
        say(f"  поломка {i} из {len(mutants)}: {m['file']}:{m['line']}  «{m['old'][:50]}» -> «{m['new'][:50]}»")
        with Broken(pr, wt) as b:
            raw = (wt / m["file"]).read_bytes()
            nl = "\r\n" if b"\r\n" in raw else "\n"
            text = norm(raw.decode("utf-8"))
            if m.get("swap"):
                text = text.replace(m["old"], m["new"])
            else:
                rows = text.split("\n")
                rows[m["line"] - 1] = m["row"]
                text = "\n".join(rows)
            b.set(m["file"], text.replace("\n", nl).encode("utf-8"))
            bad, hung = fails()
        m["killed"] = bad
        killed += bad
        res["mutants"].append({k: m[k] for k in ("file", "line", "old", "new", "killed")})
        say("    поймана" if bad else ("    зависла, не засчитана" if hung else "    НЕ ЗАМЕЧЕНА тестами"))
    if killed < max(1, pol.mutation["min_killed"] * len(mutants)):
        res["problems"].append(f"тесты заметили {killed} из {len(mutants)} поломок. Усильте тесты на строках: " +
                               ", ".join(f"{m['file']}:{m['line']}" for m in res["mutants"] if not m["killed"]))
    return res


# --- проверка целиком --------------------------------------------------------------

def port_env(pr: Project, tid: str) -> dict:
    return {"MSCLI_TASK": tid, "MSCLI_PORT": str(21000 + 10 * (int(re.sub(r"\D", "", tid) or 0) % 1000))}


def verify(pr: Project, tid: str, wt: Path, base: str, ref: str, plan: plan_mod.Plan, say=print,
           checks=True, only=None) -> dict:
    """Общие проверки проекта, команды условий K, откат и поломки. Возвращает запись для evidence.json."""
    pol, env = pr.policy, port_env(pr, tid)
    ev = {"task": tid, "code": pr.code_hash(ref), "at": now(), "checks": [], "criteria": [],
          "alive": None, "problems": []}
    if plan.kind != plan_mod.DOCS and not pol.checks:
        ev["problems"].append("в .mscli/policy.json нет ни одной проверки (checks)")
    for c in (pol.checks if checks and plan.kind != plan_mod.DOCS else []):
        say(f"  {c['name']}: {c['run']}")
        r = run(c["run"], wt, pol.timeout_sec, pr.root, env)
        ev["checks"].append({"name": c["name"], **{k: r[k] for k in ("run", "ok", "code", "timeout", "sec", "tail")}})
        say(f"    {'зелёная' if r['ok'] else 'КРАСНАЯ'}, {r['sec']} с")
        if not r["ok"]:
            ev["problems"].append(f"проверка «{c['name']}» красная:\n{r['tail']}")
    seen: dict[str, dict] = {}
    for c in plan.criteria:
        if not c.run:
            ev["criteria"].append({"id": c.id, "text": c.text, "run": "", "ok": None})
            continue
        if c.run not in seen:
            say(f"  {c.id}: {c.run}")
            seen[c.run] = run(c.run, wt, pol.timeout_sec, pr.root, env)
            say(f"    {'зелёная' if seen[c.run]['ok'] else 'КРАСНАЯ'}, {seen[c.run]['sec']} с")
        r = seen[c.run]
        ev["criteria"].append({"id": c.id, "text": c.text, "run": c.run, "ok": r["ok"], "tail": r["tail"]})
        if not r["ok"]:
            ev["problems"].append(f"{c.id} не выполнено ({c.run}):\n{r['tail']}")
    dirty = git(wt, "status", "--porcelain").strip()
    if dirty:
        ev["problems"].append("проверки оставили за собой файлы, добавьте их в .gitignore:\n" + dirty[:500])
    if not ev["problems"] and plan.kind in (plan_mod.CODE, plan_mod.REFACTOR):
        ev["alive"] = alive(pr, tid, plan, wt, base, ref, env, say, only)
        ev["problems"] += ev["alive"]["problems"]
    return ev


# --- отзыв Скептика ------------------------------------------------------------------

def reviews(pr: Project, tid: str, ref: str) -> list[dict]:
    names = [n for n in git(pr.root, "ls-tree", "--name-only", ref, f"{TASKS}/{tid}/", ok=False).split("\n")
             if re.search(r"/review-\d+\.json$", n)]
    names.sort(key=lambda n: int(re.search(r"(\d+)\.json$", n).group(1)))
    return [json.loads(show(pr.root, ref, n) or "{}") for n in names]


def reviews_needed(pr: Project, plan: plan_mod.Plan) -> int:
    r = pr.policy.review
    if plan.high_risk:
        return r["high_risk_reviews"]
    return 1 if plan.kind in r["types"] else 0


def review_problem(pr: Project, tid: str, ref: str, plan: plan_mod.Plan) -> str:
    need = reviews_needed(pr, plan)
    if not need:
        return ""
    code = pr.code_hash(ref)
    raw = show(pr.root, ref, f"{TASKS}/{tid}/verdict.sig.json")
    if raw:
        data = json.loads(raw)
        sig = data.pop("sig", "")
        if data.get("code") == code and data.get("task") == tid and sign.verify(pr.key, data, sig):
            return ""
    fresh = [r for r in reviews(pr, tid, ref) if r.get("code") == code]
    if not fresh:
        return "нет отзыва Скептика на текущий код"
    stops = [f for r in fresh for f in r["findings"] if f["severity"] == "stop"]
    if stops:
        return "Скептик нашёл то, с чем нельзя сдавать: " + "; ".join(f"{f['file']}:{f['line']} {f['claim']}" for f in stops)
    who = {r["reviewer"] for r in fresh}
    if len(who) < need:
        return f"высокий риск: нужно {need} отзыва от разных моделей, есть {len(who)} ({', '.join(sorted(who))})"
    return ""


def check_review(pr: Project, tid: str, ref: str, plan: plan_mod.Plan, data: dict) -> list[str]:
    """Отзыв принимается, только если каждая цитата правда стоит в указанном месте."""
    bad = []
    if not isinstance(data.get("checked"), list) or not isinstance(data.get("findings"), list):
        return ["нужны списки checked и findings"]

    def quote(item: dict, what: str):
        text = show(pr.root, ref, str(item.get("file", "")))
        q = " ".join(str(item.get("quote", "")).split())
        if text is None:
            bad.append(f"{what}: файла {item.get('file')} нет")
            return
        rows, n = text.splitlines(), item.get("line")
        if not isinstance(n, int) or not 1 <= n <= len(rows):
            bad.append(f"{what}: в {item.get('file')} нет строки {n}")
        elif len(q) < 4 or q not in " ".join(" ".join(rows[max(0, n - 3):n + 6]).split()):
            bad.append(f"{what}: цитаты «{q[:60]}» нет возле {item.get('file')}:{n}")

    got = set()
    for item in data["checked"]:
        got.add(str(item.get("criterion", "")).upper().replace("К", "K"))
        quote(item, f"проверка {item.get('criterion')}")
    for c in plan.criteria:
        if c.id not in got:
            bad.append(f"Скептик не проверил условие {c.id}")
    for i, f in enumerate(data["findings"], 1):
        if f.get("severity") not in ("stop", "minor"):
            bad.append(f"находка {i}: severity должно быть stop или minor")
        if not str(f.get("claim", "")).strip():
            bad.append(f"находка {i}: пустое утверждение")
        quote(f, f"находка {i}")
    return bad


# --- отчёт и общий вердикт ---------------------------------------------------------------

def report_problems(text: str | None) -> list[str]:
    if text is None:
        return ["нет отчёта report.md"]
    bad = ["в отчёте остались незаполненные места"] if plan_mod.BLANK in text else []
    parts = {p.partition("\n")[0].strip().lower(): p.partition("\n")[2].strip()
             for p in re.split(r"^## +", norm(text), flags=re.M)[1:]}
    for name in ("Что сделано", "Со слов агента, не проверено", "Не сделано и риски"):
        if not parts.get(name.lower()):
            bad.append(f"в отчёте пуст раздел «{name}»")
    return bad


def static_problems(pr: Project, tid: str, ref: str) -> tuple[plan_mod.Plan, list[str]]:
    """Всё, что можно проверить без запуска команд: план, подпись, границы, отзыв, отчёт."""
    plan = load_plan(pr, tid, ref)
    base = base_of(pr, ref)
    bad = plan_mod.check(plan, pr.policy, pr.root, base)
    sig = plan_problem(pr, tid, ref, plan)
    if sig:
        bad.append(sig)
    if not changes(pr.root, base, ref):
        bad.append("в карточке нет ни одной правки")
    bad += diff_problems(pr, tid, ref, plan)
    rv = review_problem(pr, tid, ref, plan)
    if rv:
        bad.append(rv)
    if plan.kind != plan_mod.SMALL:
        bad += report_problems(show(pr.root, ref, f"{TASKS}/{tid}/report.md"))
    landed = pr.landed()
    bad += [f"зависит от {n}, а она ещё не {DONE}" for n in plan.needs if n not in landed]
    return plan, bad
