"""Поставить MSCLI в проект: шаблоны в репозиторий, движок и хуки в .git, сторож для агентов."""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import stat
import sys
from importlib import resources
from pathlib import Path

from . import __version__, sign
from . import policy as policy_mod
from .project import RELEASES, Project, human, now
from .kit import SKILLS
from .util import Stop, git, git_ok, norm, rev, show, write, write_json

ENGINE = ".mscli/engine"
HOOKS = ("pre-commit", "pre-push", "reference-transaction")
CHECKLISTS = ("new-feature", "bugfix", "refactor", "data", "interface", "integration", "numbers", "many-agents", "existing-project")
ROLES = ("architect", "implementer", "skeptic", "integrator")
START, END = "<!-- mscli:start -->", "<!-- mscli:end -->"


def template(name: str) -> str:
    return resources.files("mscli").joinpath("templates", *name.split("/")).read_text("utf-8")


def package_dir() -> Path:
    return Path(__file__).resolve().parent


def tool_dir() -> Path | None:
    """Папка самого MSCLI, если он запущен из своих исходников, а не из копии внутри проекта."""
    src = package_dir().parent
    return src.parent if src.name == "src" else None


def not_tool(root: Path) -> None:
    """MSCLI не настраивает сам себя: иначе вместо проекта он испортит свою папку."""
    own = tool_dir()
    if own and own in (root, *root.parents):
        raise Stop("это папка самого MSCLI", "укажите полный путь к папке своего проекта, например C:\\Projects\\Расчёт")


# --- на этом компьютере -------------------------------------------------------------

def copy_engine(target: Path) -> None:
    """Движок это папка с Python-кодом, пакеты ставить не нужно."""
    fresh = target.with_name(target.name + ".new")
    shutil.rmtree(fresh, ignore_errors=True)
    shutil.copytree(package_dir(), fresh / "mscli", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    write(fresh / "__main__.py", template("engine-main.py"))
    old = target.with_name(target.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if target.exists():
        os.replace(target, old)
    os.replace(fresh, target)
    shutil.rmtree(old, ignore_errors=True)


def _sh(path) -> str:
    return "'" + str(path).replace("\\", "/").replace("'", "'\\''") + "'"


def _ascii_path(path: str, env=os.environ) -> str:
    """Путь без русских букв для .cmd: через переменную Windows, она работает в любой кодировке консоли."""
    for name in ("LOCALAPPDATA", "USERPROFILE"):
        home = env.get(name, "")
        if not path.isascii() and home and path.lower().startswith(home.lower() + "\\"):
            return f"%{name}%" + path[len(home):]
    return path


def _batch(line: str) -> bytes:
    """Текст .cmd. Если русские буквы остались, перед командой меняем кодировку консоли: cmd.exe читает файл в ней."""
    if line.isascii():
        return (line + "\r\n").encode("ascii")
    return ("@chcp 65001 >nul\r\n" + line + "\r\n").encode("utf-8")


def _previous_hooks(root: Path, common: Path) -> str:
    """Хуки, которые стояли в проекте раньше: их продолжаем вызывать."""
    old = git(root, "config", "--local", "--get", "core.hooksPath", ok=False).strip()
    if old and "mscli" not in old:
        return str((root / old).resolve())
    if old:
        cfg = common / "mscli" / "config.json"
        return json.loads(cfg.read_text("utf-8")).get("prev_hooks", "") if cfg.exists() else ""
    return str(common / "hooks")


def write_hooks(home: Path, main: str, prev: str) -> None:
    hooks = home / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    engine, py = _sh(home / "engine"), _sh(sys.executable)
    names = set(HOOKS)
    if prev and Path(prev).is_dir():
        names |= {f.name for f in Path(prev).iterdir() if f.is_file() and re.fullmatch(r"[a-z\-]+", f.name)}
    for name in names:
        lines = ["#!/bin/sh", "# Пишет MSCLI, руками не править"]
        feed = ""
        if name in ("pre-push", "reference-transaction"):
            if name == "reference-transaction":
                lines += ['[ "$1" = prepared ] || exit 0']
            lines += ["IN=$(cat)"]
            feed = 'printf "%s\\n" "$IN" | '
        if name in HOOKS:
            call = f"{feed}{py} {engine} hook {name} \"$@\" || exit 1"
            if name == "reference-transaction":  # не запускать Python на каждую мелочь
                lines += ['case "$IN" in', f"  *refs/heads/{main}*) {call} ;;", "esac"]
            else:
                lines.append(call)
        if prev:
            old = _sh(Path(prev) / name)
            lines.append(f'if [ -f {old} ]; then {feed}sh -c \'exec "$0" "$@"\' {old} "$@" || exit 1; fi')
        lines.append("exit 0")
        f = hooks / name
        write(f, "\n".join(lines) + "\n")
        f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


AGENT_FILES = {"claude": ".claude/settings.local.json", "codex": ".codex/hooks.json", "antigravity": ".agents/hooks.json"}


def guard_command(home: Path, agent: str, windows: bool | None = None) -> str:
    """Строка запуска сторожа. На Windows это один .cmd, чтобы не путаться с кавычками cmd.exe."""
    if os.name == "nt" if windows is None else windows:
        path = str(home / f"guard-{agent}.cmd")
        return f'"{path}"' if " " in path else path
    return f"{_sh(sys.executable)} {_sh(home / 'engine')} guard --agent {agent}"


def agent_config(home: Path, agent: str, old: dict, windows: bool | None = None) -> dict:
    """Добавить сторожа в настройки агента, чужие записи не трогать."""
    data = json.loads(json.dumps(old or {}))
    if agent == "antigravity":
        data["mscli-guard"] = {"enabled": True, "PreToolUse": [
            {"matcher": "*", "hooks": [{"type": "command", "command": guard_command(home, agent, windows), "timeout": 30}]}]}
        return data
    if agent == "claude":
        entry = {"matcher": "Edit|Write|MultiEdit|NotebookEdit|Read|Bash|PowerShell",
                 "hooks": [{"type": "command", "command": sys.executable,
                            "args": [str(home / "engine"), "guard", "--agent", "claude"], "timeout": 30}]}
    else:
        entry = {"matcher": "Bash|apply_patch|Edit|Write",
                 "hooks": [{"type": "command", "command": guard_command(home, agent, windows), "timeout": 30,
                            "statusMessage": "MSCLI проверяет правку"}]}
    groups = data.setdefault("hooks", {}).setdefault("PreToolUse", [])
    groups[:] = [g for g in groups if "guard" not in json.dumps(g) or "mscli" not in json.dumps(g)] + [entry]
    return data


def agent_files(pr_or_home, folder: Path) -> list[str]:
    """Записать настройки сторожа в папку. Возвращает файлы, которые тронуть нельзя (они в git)."""
    home = pr_or_home.home if isinstance(pr_or_home, Project) else pr_or_home
    skipped = []
    for agent, rel in AGENT_FILES.items():
        f = folder / rel
        if git_ok(folder, "ls-files", "--error-unmatch", rel):
            if "guard" not in f.read_text("utf-8", "replace"):
                skipped.append(rel)
            continue
        try:
            old = json.loads(f.read_text("utf-8")) if f.exists() else {}
        except ValueError:
            skipped.append(rel)
            continue
        write_json(f, agent_config(home, agent, old))
    return skipped


def install_local(root: Path, main: str, key: dict) -> list[str]:
    """Движок, хуки, сторож. Повторный запуск безопасен."""
    out = git(root, "rev-parse", "--git-common-dir").strip()
    common = (root / out).resolve()
    home = common / "mscli"
    home.mkdir(exist_ok=True)
    prev = _previous_hooks(root, common)
    copy_engine(home / "engine")
    write_json(home / "config.json", {"root": str(root), "main": main, "key": key, "prev_hooks": prev,
                                      "python": sys.executable, "version": __version__})
    write_hooks(home, main, prev)
    git(root, "config", "--local", "core.hooksPath", str(home / "hooks").replace("\\", "/"))
    if os.name == "nt":
        for agent in AGENT_FILES:
            (home / f"guard-{agent}.cmd").write_bytes(
                _batch(f'@"{_ascii_path(sys.executable)}" "%~dp0engine" guard --agent {agent}'))
    exclude = common / "info" / "exclude"
    have = exclude.read_text("utf-8", "replace") if exclude.exists() else ""
    add = [x for x in ("/.worktrees/", "/.agent-context/", *("/" + v for v in AGENT_FILES.values())) if x not in have.split()]
    if add:
        write(exclude, have.rstrip("\n") + "\n# MSCLI\n" + "\n".join(add) + "\n")
    return agent_files(home, root)


def install(start=".") -> Project:
    """Второй компьютер или свежий клон: ключ берём из проекта."""
    root = Path(git(start, "rev-parse", "--show-toplevel").strip()).resolve()
    if (root / ".git").is_file():
        raise Stop("это папка карточки", "выполните install в главной папке проекта")
    for ref in ("HEAD", "origin/HEAD"):
        raw = show(root, ref, policy_mod.PATH) if rev(root, ref) else None
        if raw:
            break
    else:
        raise Stop("в этом проекте ещё нет MSCLI", "человек: mscli init")
    data = json.loads(raw)
    main = data["main"]
    if not rev(root, f"refs/heads/{main}"):
        git(root, "branch", main, f"origin/{main}")
    if git(root, "status", "--porcelain", "--", ENGINE).strip():
        raise Stop("файлы движка в папке проекта кто-то правил", f"верните их: git checkout -- {ENGINE}")
    home_cfg = root / ".git" / "mscli" / "config.json"
    if home_cfg.exists():
        pinned = json.loads(home_cfg.read_text("utf-8"))["key"]
        if pinned != data["key"]:
            raise Stop("ключ подписи в проекте не совпадает с тем, что был на этом компьютере",
                       "если ключ меняли не вы, не продолжайте. Если вы: удалите .git/mscli и повторите install")
    skipped = install_local(root, main, data["key"])
    pr = Project(root)
    tell_skipped(skipped)
    return pr


def tell_skipped(skipped: list[str]) -> None:
    for s in skipped:
        print(f"Файл {s} уже в git проекта, я его не менял. Добавьте в него сторожа сами: mscli guard-config")


# --- новый или существующий проект ----------------------------------------------------------

def detect_checks(root: Path) -> list[dict]:
    if any((root / n).exists() for n in ("pytest.ini", "conftest.py", "tests/conftest.py")) or \
            ((root / "pyproject.toml").exists() and "pytest" in (root / "pyproject.toml").read_text("utf-8", "replace")) or \
            list((root / "tests").glob("test_*.py") if (root / "tests").is_dir() else []):
        return [{"name": "тесты", "run": "{python} -m pytest -q"}]
    pkg = root / "package.json"
    if pkg.exists():
        try:
            if "test" in json.loads(pkg.read_text("utf-8")).get("scripts", {}):
                return [{"name": "тесты", "run": "npm test --silent"}]
        except ValueError:
            pass
    for name, run in (("Cargo.toml", "cargo test --quiet"), ("go.mod", "go test ./...")):
        if (root / name).exists():
            return [{"name": "тесты", "run": run}]
    if list(root.glob("*.sln")) or list(root.glob("*.csproj")):
        return [{"name": "тесты", "run": "dotnet test --nologo"}]
    return []


def _block(old: str | None, body: str) -> str:
    """Вставить или обновить наш блок, остальной текст файла сохранить."""
    if not old or not old.strip():
        return body
    if START in old:
        return re.sub(re.escape(START) + r".*?" + re.escape(END), lambda _: body[body.index(START):].strip(), old, flags=re.S)
    return body[body.index(START):].strip() + "\n\n" + old


def lay_out(root: Path, policy: dict, github=False) -> list[str]:
    """Разложить файлы MSCLI по проекту. Чужие файлы не перезаписывать."""
    written = []

    def put(rel: str, text: str, keep=True):
        f = root / rel
        if keep and f.exists():
            return
        write(f, text)
        written.append(rel)

    def read(rel: str) -> str | None:
        f = root / rel
        return f.read_text("utf-8", "replace") if f.exists() else None

    put("AGENTS.md", _block(read("AGENTS.md"), template("AGENTS.md")), keep=False)
    claude = read("CLAUDE.md")
    if claude is None or "@AGENTS.md" not in claude:
        put("CLAUDE.md", "@AGENTS.md\n" + ("\n" + claude if claude else ""), keep=False)
    put("docs/INDEX.md", template("INDEX.md"))
    put("docs/PROJECT.md", template("PROJECT.md"))
    for name in CHECKLISTS:
        put(f"docs/checklists/{name}.md", template(f"checklists/{name}.md"))
    for name in ROLES:
        put(f"docs/roles/{name}.md", template(f"roles/{name}.md"))
    for rel in SKILLS:
        put(rel, template("skill.md"), keep=False)
    put("mscli", template("launcher.sh"), keep=False)
    put("mscli.cmd", template("launcher.cmd"), keep=False)
    attrs = read(".gitattributes") or ""
    need = [x for x in (".mscli/** text eol=lf", "/mscli text eol=lf", "/mscli.cmd text eol=crlf") if x not in attrs]
    if need:
        put(".gitattributes", (attrs.rstrip("\n") + "\n" if attrs else "") + "\n".join(need) + "\n", keep=False)
    ignore = read(".gitignore")
    if ignore is None:
        put(".gitignore", "__pycache__/\n*.pyc\n.pytest_cache/\n.venv/\nnode_modules/\n.env\n.env.*\n!.env.example\n")
    if github:
        put(".github/workflows/mscli.yml", template("github.yml").replace("{{MAIN}}", policy["main"]))
    write_json(root / policy_mod.PATH, policy)
    copy_engine(root / ENGINE)
    written += [policy_mod.PATH, ENGINE]
    return written


def new_phrase() -> str:
    human()
    print("Придумайте кодовую фразу. Ею вы подписываете планы и выпуски, агент её знать не должен.\n"
          f"Не короче {sign.MIN_PHRASE} знаков, лучше четыре случайных слова. Она нигде не хранится: забудете, "
          "придётся заводить новую подпись.")
    while True:
        one = getpass.getpass("Кодовая фраза: ")
        if len(one.strip()) < sign.MIN_PHRASE:
            print("Слишком коротко.")
        elif one != getpass.getpass("Ещё раз: "):
            print("Не совпало.")
        else:
            return one


def init(folder, main: str = "", checks: list[str] | None = None, phrase: str | None = None, say=print,
         github=False, prepare=None) -> Project:
    """prepare(root, policy): дописать файлы проекта до первой подписи, вернуть их список."""
    root = Path(folder).resolve()
    not_tool(root)
    if phrase is None:
        human()
    if not git_ok(root, "rev-parse", "--git-dir"):
        git(root, "init", "-q", "-b", main or "main")
        say("Создал новый проект git.")
    if git(root, "rev-parse", "--show-toplevel").strip() and \
            Path(git(root, "rev-parse", "--show-toplevel").strip()).resolve() != root:
        raise Stop("это не корень проекта git", "перейдите в его главную папку")
    if not git(root, "config", "user.email", ok=False).strip():
        raise Stop("git не знает, кто вы", 'git config --global user.name "Имя" и git config --global user.email "почта"')
    branch = git(root, "symbolic-ref", "--short", "HEAD", ok=False).strip()
    if not branch:
        raise Stop("не выбрана ветка", "git switch main")
    if main and branch != main:
        raise Stop(f"сейчас ветка {branch}, а не {main}", f"git switch {main}")
    main = branch
    if rev(root, "HEAD") and show(root, "HEAD", policy_mod.PATH):
        raise Stop("MSCLI уже стоит в этом проекте", "на новом компьютере: mscli install; новая версия: mscli upgrade")
    staged = git(root, "diff", "--cached", "--name-only").split()
    if staged:
        raise Stop("в git уже отложены ваши файлы", "сначала сохраните их: git commit", staged[:10])
    loose = git(root, "status", "--porcelain", "--untracked-files=normal").splitlines()
    if not rev(root, "HEAD") and loose:
        raise Stop("в папке есть файлы, но в git они ещё не сохранены, и агенты в папках карточек их не увидят",
                   "уберите лишнее в .gitignore (ключи, .env, большие данные), затем git add -A и git commit -m \"Начало\", "
                   "и повторите init", [x[3:] for x in loose[:10]])
    phrase = phrase or new_phrase()
    key = sign.new_key(phrase)
    policy = json.loads(json.dumps(policy_mod.DEFAULT))
    policy.update(main=main, key=key,
                  checks=[{"name": f"проверка {i}" if i > 1 else "тесты", "run": c} for i, c in enumerate(checks, 1)]
                  if checks else detect_checks(root))
    if not rev(root, "HEAD"):
        git(root, "commit", "-q", "--allow-empty", "-m", "Начало проекта")
    written = (prepare(root, policy) if prepare else []) + lay_out(root, policy, github)
    if os.name != "nt":  # на Windows прав на запуск нет, а git запомнил бы их как вечную правку
        (root / "mscli").chmod(0o755)
    git(root, "add", "-f", "--", *written)
    git(root, "commit", "-q", "-m", "MSCLI: правила, шаблоны и движок", "--", *written)
    skipped = install_local(root, main, key)
    pr = Project(root)
    _genesis(pr, phrase, "MSCLI установлен")
    tell_skipped(skipped)
    say(f"Готово: {len(written)} файлов MSCLI в ветке {main}.")
    if loose:
        say(f"Внимание: у вас есть несохранённые правки ({len(loose)}), я их не трогал. "
            "Агенты работают от сохранённого кода и этих правок не увидят.")
    if not policy["checks"]:
        say("Проверок проекта не нашёл. Впишите команду тестов в .mscli/policy.json, поле checks (это войдёт в первую карточку).")
    return pr


def _genesis(pr: Project, phrase: str, title: str) -> None:
    from .flow import commit
    m = {"kind": "pack", "id": "P-000", "base": pr.main_sha, "code": pr.code_hash(pr.main_ref), "adopt": True,
         "tasks": [], "checks": [], "title": title, "at": now()}
    path = f"{RELEASES}/P-000.json"
    write_json(pr.root / path, {**m, "sig": sign.sign(phrase, pr.key, m)})
    commit(pr.root, "P-000: подписано человеком", path)


def upgrade(pr: Project, phrase: str | None = None, say=print) -> None:
    """Новая версия движка. Меняет защищённые файлы, поэтому только с подписью."""
    from .flow import _next_id, discard, move_main, seal
    from .project import ask_phrase
    if pr.common in package_dir().parents or (pr.root / ENGINE) in package_dir().parents:
        raise Stop("это движок самого проекта", r"запустите новую версию: C:\Tools\MSCLI\mscli.cmd upgrade")
    why = pr.signed_state(pr.main_ref)
    if why:
        raise Stop(f"ветка {pr.main}: {why}", "сначала mscli pack --adopt")
    if phrase is None:
        human()
        print(f"Обновление MSCLI {pr.config.get('version')} -> {__version__}. Правила, паспорт и чек-листы проекта не меняются.")
        phrase = ask_phrase(pr.key)
    with pr.state() as st:
        pid = _next_id(pr, st, "P")
        st["packs"][pid] = {"status": "сборка", "tasks": [], "at": now()}
    wt, base = pr.worktree(pid), pr.main_sha
    git(pr.root, "worktree", "add", "-q", "-b", pr.branch(pid), str(wt), base)
    try:
        copy_engine(wt / ENGINE)
        git(wt, "add", "-A", "-f", "--", ENGINE)
        if git(wt, "diff", "--cached", "--name-only").strip():
            git(wt, "commit", "-q", "--no-verify", "-m", f"MSCLI {__version__}")
        m = {"kind": "pack", "id": pid, "base": base, "code": pr.code_hash(pr.branch(pid)), "adopt": True, "tasks": [],
             "checks": [], "title": f"MSCLI {__version__}", "at": now()}
        seal(pr, wt, m, phrase)
        move_main(pr, pr.branch(pid))
    finally:
        discard(pr, pid)
    install_local(pr.root, pr.main, pr.key)
    say(f"MSCLI обновлён до {__version__}.")


def _same_engine(pr: Project) -> bool:
    ours, theirs = pr.home / "engine" / "mscli", pr.root / ENGINE / "mscli"
    if not theirs.is_dir():
        return True  # открыта ветка без MSCLI
    names = {f.relative_to(theirs) for f in theirs.rglob("*") if f.is_file() and f.suffix != ".pyc"}
    return all((ours / n).exists() and norm((ours / n).read_text("utf-8")) == norm((theirs / n).read_text("utf-8")) for n in names)


def doctor(pr: Project) -> list[tuple[bool, str]]:
    """Что стоит и работает, а что молча отвалилось."""
    out = []
    hp = git(pr.root, "config", "--get", "core.hooksPath", ok=False).strip()
    out.append((Path(hp or ".") == pr.home / "hooks" or hp == str(pr.home / "hooks").replace("\\", "/"),
                "хуки git подключены" if hp else "хуки git отключены, выполните mscli install"))
    out.append((Path(pr.config.get("python", "")).exists(), f"Python для хуков: {pr.config.get('python')}"))
    out.append((_same_engine(pr), "движок той же версии, что в проекте" if _same_engine(pr) else
                "движок на этом компьютере старее, чем в проекте: mscli install"))
    pol = pr.policy
    out.append((pol.key == pr.key, "ключ подписи совпадает с проектом"))
    out.append((not pr.signed_state(pr.main_ref), f"ветка {pr.main}: " + (pr.signed_state(pr.main_ref) or "подписана")))
    out.append((bool(pol.checks), "проверки проекта: " + (", ".join(c["run"] for c in pol.checks) or "не заданы")))
    for agent, rel in AGENT_FILES.items():
        f = pr.root / rel
        ok = f.exists() and "guard" in f.read_text("utf-8", "replace")
        out.append((ok, f"сторож {agent}: {rel}" + ("" if ok else " не настроен, mscli install")))
    ver = git(pr.root, "version").split()[2]
    nums = [int(x) for x in re.findall(r"\d+", ver)[:2]]
    out.append((nums >= [2, 28], f"git {ver}" + ("" if nums >= [2, 28] else ": нужен 2.28 или новее, иначе ветка не защищена")))
    return out
