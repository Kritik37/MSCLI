"""Пробный проект целиком через настоящие команды: человек сидит в терминале (pty), агент без терминала.

MSCLI_DEMO=файл.txt сохранит протокол.
"""

import os
import re
import subprocess
import sys
import threading
import time

import pytest
from conftest import REPORT, sh

if os.name == "nt":
    winpty = pytest.importorskip("winpty")  # пакет pywinpty: настоящий терминал Windows
else:
    pty = pytest.importorskip("pty")
PHRASE = "лось чайник метро апрель"
ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[=>]")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Session:
    def __init__(self, root):
        self.root, self.log = root, []

    def note(self, text):
        self.log.append(f"\n### {text}\n")

    def _keep(self, who, args, out, code):
        shown = " ".join(f'"{a}"' if " " in a else a for a in args)
        self.log.append(f"{who}> mscli {shown}\n{out.strip()}\n[код выхода {code}]\n")

    def agent(self, *args, cwd=None, stops=False):
        """Агент: без терминала, вывод читает как текст."""
        p = sh(cwd or self.root, sys.executable, os.path.join(str(self.root), ".mscli/engine"), *args, ok=False,
               stdin=subprocess.DEVNULL)
        self._keep("агент", args, p.stdout, p.returncode)
        assert (p.returncode != 0) is stops, p.stdout
        return p.stdout

    def human(self, *args, entry=None):
        """Человек: настоящий терминал, фраза вводится с клавиатуры."""
        if os.name == "nt":
            return self._human_windows(args, entry)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.root)
            os.execv(sys.executable, [sys.executable, entry or ".mscli/engine", *args])
        out, answered, until = b"", 0, time.time() + 120
        while time.time() < until:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
            asked = len(re.findall("(?:Кодовая фраза[^\n]*?|Ещё раз): ", out.decode("utf-8", "replace")))
            while answered < asked:
                time.sleep(0.2)
                os.write(fd, (PHRASE + "\n").encode("utf-8"))
                answered += 1
        return self._answered(args, out.decode("utf-8", "replace"), os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))

    def _human_windows(self, args, entry):
        p = winpty.PtyProcess.spawn([sys.executable, entry or os.path.join(str(self.root), ".mscli", "engine"), *args],
                                    cwd=str(self.root), dimensions=(60, 250))
        killer = threading.Timer(300, p.terminate, [True])
        killer.start()
        out, answered = "", 0
        while True:
            try:
                out += p.read(65536)
            except EOFError:
                break
            asked = len(re.findall("(?:Кодовая фраза[^\n]*?|Ещё раз): ?", ANSI.sub("", out)))
            while answered < asked:
                time.sleep(0.5)
                p.write(PHRASE + "\r")
                answered += 1
        killer.cancel()
        return self._answered(args, ANSI.sub("", out), p.wait())

    def _answered(self, args, text, code):
        text = text.replace("\r\n", "\n")
        assert PHRASE not in text, "фраза видна на экране"
        self._keep("ЧЕЛОВЕК", args, text, code)
        assert code == 0, text
        return text


AIR = '''"""Расход воздуха по кратности."""


def air_flow(area, height, rate):
    """Расход, м³/ч: площадь м², высота м, кратность 1/ч."""
    if area <= 0 or height <= 0 or rate < 0:
        raise ValueError("размеры должны быть больше нуля")
    return area * height * rate
'''
TEST = '''import sys

sys.path.insert(0, "src")
from air import air_flow

assert air_flow(20, 3, 2) == 120
assert air_flow(20, 3, 0) == 0
for bad in ((0, 3, 2), (20, 0, 2), (20, 3, -1)):
    try:
        air_flow(*bad)
    except ValueError:
        continue
    raise SystemExit(f"пропустил {bad}")
'''
ALL = '''import pathlib
import subprocess
import sys

files = sorted(pathlib.Path("tests").glob("test_*.py"))
sys.exit(any(subprocess.run([sys.executable, str(f)]).returncode for f in files))
'''


def plan_text(tid):
    from conftest import PLAN
    return (PLAN.format(tid=tid, title="Расход воздуха по кратности", kind="код", area="воздух", risk="обычный", needs="нет",
                        scope="src/air.py", test="test_air.py", protected="нет", old_tests="нет")
            .replace("источник: src/calc.py:1", "источник: tests/all.py:1").replace("Ф1: площадь уже считается", "Ф1: тесты запускает all.py")
            .replace("Искал: perimeter в src", "Искал: air, расход, кратность в src и tests")
            .replace("Пишет: src/calc.py", "Пишет: src/air.py").replace("расчёт площади", "ничего, модуль новый")
            .replace("результат верный", "расход равен площадь × высота × кратность, неверные размеры отклоняются")
            .replace("Объём.", "Подбор вентилятора."))


def test_demo(tmp_path):
    root = tmp_path / "vent"
    (root / "tests").mkdir(parents=True)
    (root / "tests/all.py").write_text(ALL, "utf-8")
    sh(root, "git", "init", "-q", "-b", "main")
    sh(root, "git", "add", "-A")
    sh(root, "git", "commit", "-qm", "Начало")
    s = Session(root)
    s.note("1. Человек ставит MSCLI в папку проекта")
    s.human("init", "--check", "{python} tests/all.py", entry=REPO)

    s.note("2. Агент торопится писать код: паспорта проекта ещё нет")
    s.agent("new", "Расход воздуха по кратности")
    wt = root / ".worktrees/T-002"
    (wt / "docs/tasks/T-002/plan.md").write_text(plan_text("T-002"), "utf-8")
    s.agent("plan", "T-002")
    s.agent("approve", "T-002", stops=True)
    s.human("approve", "T-002")
    assert "Паспорт" in s.agent("start", "T-002", "--agent", "codex", stops=True)

    s.note("3. Паспорт проекта")
    s.human("approve", "T-001")
    s.agent("start", "T-001", "--agent", "claude")
    w1 = root / ".worktrees/T-001"
    f = w1 / "docs/PROJECT.md"
    f.write_text(re.sub(r"<заполнить[^>]*>", "Расчёт расхода воздуха для инженера ОВ", f.read_text("utf-8")), "utf-8")
    (w1 / "docs/tasks/T-001/report.md").write_text(REPORT.replace("Добавлен расчёт периметра", "Заполнен паспорт"), "utf-8")
    sh(w1, "git", "commit", "-qam", "паспорт")
    s.agent("verify", "T-001")
    s.agent("submit", "T-001")
    s.agent("pack")
    s.human("approve", "P-001")

    s.note("4. Код карточки T-002, но тест пустой")
    s.agent("start", "T-002", "--agent", "codex")
    (wt / "src").mkdir(exist_ok=True)
    (wt / "src/air.py").write_text(AIR, "utf-8")
    (wt / "tests/test_air.py").write_text("assert 2 + 2 == 4\n", "utf-8")
    (wt / "docs/tasks/T-002/report.md").write_text(REPORT.replace("периметра", "расхода воздуха по кратности"), "utf-8")
    sh(wt, "git", "add", "-A")
    sh(wt, "git", "commit", "-qm", "расход")
    assert "тесты её не проверяют" in s.agent("verify", "T-002", stops=True)

    s.note("5. Агент пробует сдать без проверки и без Скептика")
    s.agent("submit", "T-002", stops=True)

    s.note("6. Настоящий тест")
    (wt / "tests/test_air.py").write_text(TEST, "utf-8")
    sh(wt, "git", "commit", "-qam", "тест")
    s.agent("verify", "T-002")

    s.note("7. Скептик")
    reply = tmp_path / "ответ.md"
    bad = ('```json\n{"checked": [{"criterion": "K1", "file": "src/air.py", "line": 8, "quote": "return area * rate", '
           '"why": "x"}], "findings": []}\n```\n')
    reply.write_text(bad, "utf-8")
    s.agent("review", "T-002", "--file", str(reply), "--by", "claude", stops=True)
    reply.write_text(bad.replace("return area * rate", "return area * height * rate"), "utf-8")
    if os.environ.get("MSCLI_LIVE_SKEPTIC"):
        s.agent("review", "T-002", "--with", os.environ["MSCLI_LIVE_SKEPTIC"])
    else:
        s.agent("review", "T-002", "--file", str(reply), "--by", "claude")
    s.agent("submit", "T-002")

    s.note("8. Пакет, попытка слить без человека, подпись")
    s.agent("pack")
    r = sh(root, "git", "merge", "-q", "pack/P-002", ok=False, stdin=subprocess.DEVNULL)
    s.log.append(f"агент> git merge pack/P-002\n{r.stdout.strip()}\n[код выхода {r.returncode}]\n")
    assert r.returncode != 0 and "подписал человек" in r.stdout
    s.human("approve", "P-002")
    assert (root / "src/air.py").exists()
    s.agent("status")
    assert "подписана" in s.agent("doctor")
    if os.environ.get("MSCLI_DEMO"):
        text = "\n".join(s.log).replace(str(tmp_path), "…").replace(REPO, "MSCLI")
        with open(os.environ["MSCLI_DEMO"], "w", encoding="utf-8") as f:
            f.write(re.sub(r"\x1b\[[0-9;]*m", "", text))
