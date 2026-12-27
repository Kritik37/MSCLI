"""Мастер настройки и один экран: помнить команды не нужно."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import flow, gate, kit, scan
from . import install as inst
from . import policy as policy_mod
from .project import ACTIVE, PLAN, STUCK, Project, find_common_dir, human
from .util import Stop, git, git_ok, match, rev, write

NEW_CEILING = 5000
BIG = 5_000_000


def ask(text: str, default: str = "") -> str:
    got = input(f"{text}{f' [{default}]' if default else ''}: ").strip()
    return got or default


def must(text: str) -> str:
    while True:
        got = ask(text)
        if len(got) >= 3 and "<" not in got:
            return got
        print("  Хватит одной фразы, но без неё агент будет гадать.")


def yes(text: str, default=True) -> bool:
    got = ask(f"{text} ({'Enter: да, н: нет' if default else 'д: да, Enter: нет'})").lower()
    return default if not got else got[0] in "дyl"


def choose(text: str, items: list[str], default: int = 1) -> int:
    """Номер выбранной строки, с нуля."""
    for i, item in enumerate(items, 1):
        print(f"  {i}. {item}")
    while True:
        got = ask(text, str(default))
        if got.isdigit() and 1 <= int(got) <= len(items):
            return int(got) - 1
        print("  Введите номер из списка.")


# --- мастер ------------------------------------------------------------------------

def _save_files(root: Path) -> None:
    """В папке есть файлы, но git их не знает: убрать секреты и большое, остальное сохранить."""
    loose = [x[3:] for x in git(root, "status", "--porcelain", "--untracked-files=all", "-z").split("\0") if x]
    if not loose or rev(root, "HEAD"):
        return
    pol, hide, big = policy_mod.DEFAULT, [], []
    for rel in loose:
        f = root / rel
        size = f.stat().st_size if f.is_file() else 0
        if match(rel, pol["secret_files"]) and not match(rel, pol["not_secret"]):
            hide.append(rel)
        elif size > BIG:
            big.append(rel)
        elif size < 1_000_000 and scan.secrets(f.read_text("utf-8", "replace") if f.is_file() else ""):
            hide.append(rel)
    print(f"\nВ папке {len(loose)} файлов, git их ещё не хранит. Агенты видят только то, что сохранено в git.")
    for title, names in (("Похоже на ключи и пароли, в git не положу", hide), ("Большие, больше 5 МБ, в git не положу", big)):
        if names:
            print(f"  {title}: {', '.join(names[:6])}{' и ещё ' + str(len(names) - 6) if len(names) > 6 else ''}")
    if not yes(f"Сохранить остальные ({len(loose) - len(hide) - len(big)})?"):
        raise Stop("без этого агенты не увидят ваш код", "сохраните нужное в git сами и запустите mscli снова")
    if hide or big:
        f = root / ".gitignore"
        old = f.read_text("utf-8", "replace").rstrip("\n") + "\n" if f.exists() else ""
        write(f, old + "# секреты и большие файлы, добавил MSCLI\n" + "".join(
            "/" + re.sub(r"([\\*?\[\]! #])", r"\\\1", n.replace("\\", "/")) + "\n" for n in hide + big))
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Начало проекта")


def _identity(root: Path) -> None:
    if git(root, "config", "user.email", ok=False).strip() and git(root, "config", "user.name", ok=False).strip():
        return
    print("\ngit подписывает сохранения именем. Это один раз на компьютер.")
    git(root, "config", "--global", "user.name", must("Ваше имя"))
    git(root, "config", "--global", "user.email", must("Почта (останется в истории проекта)"))


def _modules(root: Path) -> str:
    dirs = {}
    for f in git(root, "ls-files", "-z", "--", *gate.CODE_FILES, ok=False).split("\0"):
        if f and not f.startswith(".mscli/"):
            top = f.split("/")[0] + "/" if "/" in f else "корень"
            dirs[top] = dirs.get(top, 0) + 1
    rows = [f"| {d.rstrip('/')} | {d} | файлов с кодом: {n}, назначение уточнит первая карточка | не выяснено |"
            for d, n in sorted(dirs.items(), key=lambda x: -x[1])[:12]]
    return "\n".join(rows or ["| программа | src/ | вся логика | человек, который её запускает |"])


def passport(root: Path, a: dict, checks: list[str], tools: list[str]) -> str:
    cat = kit.catalog()["tools"]
    ready = [f"- {x}" for x in a["type"]["ready"]] + [f"- MCP {cat[t]['title']}: {cat[t]['why']}" for t in tools]
    parts = {
        "Зачем и для кого": f"{a['what']}\n\nКто пользуется и как делает это сейчас: {a['who']}",
        "Готово, когда": a["done"],
        "Где узкое место": a["bottle"] or "Пока не выяснено. Первая карточка должна проверить, что тормозит сильнее всего: код, данные или договорённости.",
        "Из чего состоит": "| Модуль | Папка | За что отвечает | Кто читает его результат |\n|---|---|---|---|\n" + _modules(root),
        "Из чего собираем": "Сначала готовое, своё пишем только там, где готового нет. С чего начать поиск:\n\n"
                            + "\n".join(ready or ["- готовое ищем под каждую задачу"]),
        "Данные и секреты": "Ключи и пароли только в файле `.env`, он в git не попадает. Данные заказчика наружу не отправлять без слова человека.",
        "Как проверяем": "Команда: " + (", ".join(f"`{c}`" for c in checks) or "пока нет, её добавит первая карточка")
                         + ". Она не заменяет взгляд человека на готовый результат.",
        "Чего не делаем": a["skip"] or "Настройки и функции «на будущее».",
        "Решения": f"- {time.strftime('%d.%m.%Y')}: проект ведёт MSCLI, вид «{a['type']['title']}», потолок своего кода "
                   f"{a['ceiling']} строк. Поднять его может только человек в подписанном плане.",
    }
    return "# Паспорт проекта\n\nСобран мастером из ответов человека. Агент читает его перед каждой карточкой.\n\n" + \
        "\n\n".join(f"## {k}\n\n{v}" for k, v in parts.items()) + "\n"


def _skeleton(root: Path) -> list[str]:
    """Маленькая программа, которая уже запускается, и тест к ней: проверкам есть что проверять."""
    files = {
        "src/main.py": '"""Точка входа. Запуск: python src/main.py"""\n\n\ndef main() -> str:\n'
                       '    return "Проект создан, первая задача впереди"\n\n\nif __name__ == "__main__":\n    print(main())\n',
        "tests/test_start.py": '"""Программа запускается."""\n\nimport subprocess\nimport sys\nimport unittest\n'
                               'from pathlib import Path\n\nMAIN = Path(__file__).resolve().parents[1] / "src" / "main.py"\n\n\n'
                               'class Start(unittest.TestCase):\n    def test_runs(self):\n'
                               '        self.assertEqual(subprocess.run([sys.executable, str(MAIN)]).returncode, 0)\n',
    }
    for rel, text in files.items():
        write(root / rel, text)
    return list(files)


def _pytest() -> str:
    """pytest, если он есть или человек разрешил поставить, иначе встроенный unittest."""
    def there() -> bool:
        return subprocess.run([sys.executable, "-m", "pytest", "--version"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0
    if not there() and yes("Для проверок нужен pytest, это программа запуска тестов. Поставить?"):
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pytest"])
    return "{python} -m pytest -q" if there() else "{python} -m unittest discover -s tests"


def _tools(kind: dict) -> list[str]:
    tools, before = kit.catalog()["tools"], kit.remembered().get("tools", {})
    pick = [t for t in before.get(kind["id"], kind["tools"]) if t in tools]
    print("\nИнструменты (MCP) для всех агентов сразу:")
    for i, (name, t) in enumerate(tools.items(), 1):
        print(f"  {i}. [{'x' if name in pick else ' '}] {t['title']}: {t['why']} ({t['note']})")
    got = ask("Enter: оставить так, или номера нужных через пробел, 0: без них")
    if got:
        names = list(tools)
        pick = [names[int(n) - 1] for n in re.findall(r"\d+", got) if 1 <= int(n) <= len(names)]
    kit.remember(tools={**before, kind["id"]: pick})
    return pick


def connect() -> None:
    """Показать, какой агент какие MCP видит, и подключить недостающие остальным."""
    here = kit.present()
    if not here:
        print("Агентов на этом компьютере не нашёл. Поставите любой, MSCLI его подхватит.")
        return
    have = kit.installed()
    print("\nНа этом компьютере:")
    for a in here:
        print(f"  {kit.AGENTS[a]}: {', '.join(sorted(have[a])) or 'своих MCP нет'}")
    todo, by_hand = kit.gaps(have, here)
    if todo:
        names = sorted({n for _, n, _ in todo})
        if yes(f"Подключить {', '.join(names)} тем агентам, у кого их нет?"):
            for a, name, s in todo:
                why = kit.share(a, name, s)
                print(f"  {kit.AGENTS[a]}, {name}: {'подключил' if not why else 'не вышло, ' + why}")
    if by_hand:
        print("  Эти работают с ключами, их подключите сами: " + "; ".join(by_hand))


def projects_dir() -> Path:
    """Где создавать проект, если человек ввёл одно название без пути."""
    return Path(os.environ.get("SystemDrive", "C:") + "\\Projects") if os.name == "nt" else Path.home() / "Projects"


def target(text: str) -> Path:
    """Папка проекта по ответу человека. Одно название это папка в общем месте, а не там, откуда запущен MSCLI."""
    text = text.strip().strip("\"'").strip()
    if not text:
        raise Stop("папка проекта не названа", "запустите mscli снова и введите путь или название")
    folder = Path(text).expanduser()
    folder = Path(os.path.abspath(folder if folder.is_absolute() else projects_dir() / folder))
    inst.not_tool(folder)
    if not folder.exists() and not yes(f"Создать новую папку {folder}?"):
        raise Stop("папка не создана", "запустите mscli снова и введите полный путь")
    return folder


def wizard(folder: Path) -> Project:
    human()
    started = time.time()
    root = folder.resolve()
    inst.not_tool(root)
    root.mkdir(parents=True, exist_ok=True)
    if git_ok(root, "rev-parse", "--git-dir"):
        top = Path(git(root, "rev-parse", "--show-toplevel").strip()).resolve()
        if top != root and not yes(f"Папка {root} лежит внутри проекта {top}. Настроить весь этот проект?", default=False):
            raise Stop("папка внутри чужого проекта git", "выберите для своего проекта отдельную папку")
        root = top
    else:
        git(root, "init", "-q", "-b", "main")
    print(f"\nНастраиваю проект в папке {root}\nОтвечайте коротко, это потом можно поправить.\n")
    _identity(root)
    _save_files(root)
    has_code = bool(git(root, "ls-files", "--", *gate.CODE_FILES, ok=False).strip())

    types = kit.catalog()["types"]
    print("Что это за проект?")
    a: dict = {"type": types[choose("Номер", [t["title"] for t in types])]}
    a["what"] = must("Что он должен делать, одной фразой")
    a["who"] = must("Кто им пользуется и как делает это сейчас")
    a["done"] = must("По чему поймёте, что готово (лучше с числом)")
    a["bottle"] = ask("Что тормозит сильнее всего: код, данные, люди (Enter: пока не знаю)")
    a["skip"] = ask("Чего точно не делать (Enter: пропустить)")
    tools = _tools(a["type"])

    checks = [c["run"] for c in inst.detect_checks(root)]
    skeleton = not has_code and a["type"]["python"]
    if skeleton:
        checks = [_pytest()]
    elif not checks:
        got = ask("Какой командой проверяется проект (Enter: пока нет)")
        checks = [got] if got else []

    def prepare(top: Path, policy: dict) -> list[str]:
        have = gate.count_lines(top, "HEAD", policy_mod.Policy(policy)) if has_code else 0
        a["ceiling"] = max(NEW_CEILING, (int(have * 1.1) // 1000 + 1) * 1000)
        policy["limits"]["code_lines"] = a["ceiling"]
        files, skipped = kit.add_project(top, tools)
        if skipped:
            print("Не тронул настройки, которых нет в git: " + ", ".join(skipped))
        files += _skeleton(top) if skeleton else []
        if not (top / "docs/PROJECT.md").exists():
            write(top / "docs/PROJECT.md", passport(top, a, checks, tools))
            files.append("docs/PROJECT.md")
        return files

    print()
    pr = inst.init(root, checks=checks, prepare=prepare, say=lambda s: print(s) if s.startswith("Внимание") else None)
    connect()
    print(f"\nГотово за {max(1, round((time.time() - started) / 60))} мин. Настроены правила, паспорт, проверки, навык /mscli"
          + (f", MCP: {', '.join(kit.catalog()['tools'][t]['title'] for t in tools)}" if tools else "") + ".")
    print("При первом запуске агент спросит, доверять ли папке и её MCP: ответьте да. В Codex ещё выполните /hooks и подтвердите хук.")
    return pr


# --- один экран ---------------------------------------------------------------------

def waiting(pr: Project) -> list[tuple[str, str, str]]:
    """Что ждёт человека: (вид, номер, строка для списка)."""
    st, out = pr.read_state(), []
    for tid, t in st["tasks"].items():
        if t["status"] not in ACTIVE:
            continue
        if t["status"] == STUCK:
            out.append(("вопрос", tid, f"{tid}: ответить агенту. {t['why']}"))
            continue
        step = flow.next_step(pr, tid, t)
        if step.startswith("ВЫ"):
            kind = "спор" if "--verdict" in step else "план"
            out.append((kind, tid, f"{tid}: {'решить спор со Скептиком' if kind == 'спор' else 'подписать план'}. {t['title']}"))
    out += [("пакет", pid, f"{pid}: подписать готовое ({', '.join(d['tasks']) or 'чужие коммиты'})")
            for pid, d in st["packs"].items() if d["status"] == "ждёт подписи"]
    return out


def sign_one(pr: Project, kind: str, tid: str) -> None:
    if kind == "пакет":
        print(f"\nПосмотреть файлы: {pr.worktree(tid)}")
        flow.approve_pack(pr, tid)
    elif kind == "план":
        flow.approve_plan(pr, tid)
        print("План подписан. Отдайте карточку агенту, пункт 3.")
    elif kind == "спор":
        flow.approve_verdict(pr, tid)
    else:
        text = ask("Ваш ответ (Enter: вернусь позже)")
        if text:
            flow.answer(pr, tid, text)
            print("Ответ записан. Отдайте карточку агенту, пункт 3.")


def _clip(text: str) -> bool:
    if os.name != "nt":
        return False
    try:
        return subprocess.run(["clip"], input=text.encode("utf-16")).returncode == 0
    except OSError:
        return False


def give(pr: Project, tid: str) -> None:
    """Запустить агента с готовой просьбой или положить её в буфер."""
    run = ".\\mscli" if os.name == "nt" else "./mscli"
    text = f"Сделай карточку {tid} через MSCLI. Запусти {run} brief {tid} и действуй по нему, пока не дойдёшь до моей подписи."
    agents = [a for a in kit.present() if a != "antigravity" or kit.find_agent(a)]
    last = kit.remembered().get("agent", "")
    names = [f"{kit.AGENTS[a]}, открыть здесь" for a in agents] + ["Скопирую текст в другого агента"]
    i = choose("Кому отдать", names, agents.index(last) + 1 if last in agents else 1)
    if i == len(agents):
        print(f"\n{text}\n" + ("Текст уже в буфере, вставьте его агенту." if _clip(text) else "Скопируйте эту строку агенту."))
        return
    kit.remember(agent=agents[i])
    flag = ["-i"] if agents[i] == "antigravity" else []
    subprocess.run([kit.find_agent(agents[i]), *flag, text], cwd=str(pr.root))


def _open(path: Path) -> None:
    if os.name == "nt":
        os.startfile(path)  # noqa: S606
    else:
        print(path)


def _short(pr: Project) -> str:
    st, out = pr.read_state(), []
    why = pr.signed_state(pr.main_ref)
    out.append(f"{pr.root.name}: " + ("всё принято вами" if not why else f"в главную ветку что-то попало без вас ({why})"))
    top = gate.code_ceiling(pr)
    if top:
        out.append(f"Своего кода {gate.code_lines(pr, pr.main_ref)} строк из {top}")
    if pr.paused():
        out.append("Защита на паузе")
    for tid, t in st["tasks"].items():
        if t["status"] in ACTIVE:
            out.append(f"  {tid}. {t['title']} [{t['status']}{', ' + t['agent'] if t.get('agent') else ''}]")
    return "\n".join(out)


def screen(pr: Project) -> None:
    human()
    while True:
        try:
            gate.recover(pr)
            wait = waiting(pr)
            print("\n" + "─" * 60 + f"\n{_short(pr)}\n")
            print(f"  1. Новая задача\n  2. Подписать и ответить{f'   ← ждёт вас: {len(wait)}' if wait else ''}\n"
                  "  3. Отдать карточку агенту\n  4. Инструменты и защита\n  5. Паспорт и инструкция\n  0. Выход")
            got = ask("Номер", "2" if wait else "1")
            if got == "0":
                return
            if got == "1":
                text = must("Что сделать, своими словами")
                tid = flow.new(pr, text)
                print(f"{tid} заведена. Агент сначала напишет план, вы его подпишете.")
                give(pr, tid)
            elif got == "2":
                if not wait:
                    print("Сейчас вас ничего не ждёт.")
                    continue
                i = choose("Что открыть", [w[2] for w in wait]) if len(wait) > 1 else 0
                sign_one(pr, wait[i][0], wait[i][1])
            elif got == "3":
                open_ = [(t, d) for t, d in pr.read_state()["tasks"].items() if d["status"] in ACTIVE and d["status"] != STUCK]
                if not open_:
                    print("Открытых карточек нет, начните с новой задачи.")
                    continue
                i = choose("Какую", [f"{t}. {d['title']}" + (" (нужен план)" if d["status"] == PLAN else "") for t, d in open_]) \
                    if len(open_) > 1 else 0
                give(pr, open_[i][0])
            elif got == "4":
                print("\nMCP в проекте: " + (", ".join(kit.in_project(pr.root)) or "нет"))
                connect()
                for ok, text in inst.doctor(pr):
                    print(("  есть  " if ok else "  НЕТ   ") + text)
            elif got == "5":
                _open(pr.root / "docs" / "PROJECT.md")
                print("Инструкция: https://github.com/Kritik37/MSCLI/blob/main/docs/GUIDE.md")
        except Stop as e:
            print(f"\n{e}")


def open_any() -> None:
    """Запуск без команды: проект уже настроен, настроен на другом компьютере или его ещё нет."""
    human()
    here = Path.cwd()
    own = inst.tool_dir()
    if own and own in (here.resolve(), *here.resolve().parents):
        here = target(ask(f"Папка проекта: полный путь или название (тогда создам в {projects_dir()})"))
        here.mkdir(parents=True, exist_ok=True)
    common = find_common_dir(here)
    if common and (common / "mscli" / "config.json").exists():
        return screen(Project(here))
    if common and rev(here, "HEAD") and git_ok(here, "cat-file", "-e", f"HEAD:{policy_mod.PATH}"):
        print("Проект уже настроен на другом компьютере, подключаю этот.")
        pr = inst.install(here)
        connect()
        return screen(pr)
    screen(wizard(here))
