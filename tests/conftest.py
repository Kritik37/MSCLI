"""Каждый тест работает на настоящем проекте git во временной папке."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mscli import flow, install, plan, project  # noqa: E402

PHRASE = "четыре случайных слова тут"

# Тесты пробного проекта это простые скрипты: так весь набор идёт быстрее.
ALL = "{python} tests/all.py"
RUN = "\n\nfor name, fn in list(globals().items()):\n    if name.startswith('test_'):\n        fn()\n"
RUN_ALL = ("import pathlib, subprocess, sys\nbad = [f for f in sorted(pathlib.Path('tests').glob('test_*.py'))\n"
           "       if subprocess.run([sys.executable, str(f)]).returncode]\nsys.exit(bool(bad))\n")

CALC = "def area(a, b):\n    return a * b\n"
TEST_CALC = "import sys\nsys.path.insert(0, 'src')\nfrom calc import area\n\n\ndef test_area():\n    assert area(2, 3) == 6\n" + RUN

PLAN = """# {tid}. {title}

Тип: {kind}
Модуль: {area}
Оценка, мин: 20
Риск: {risk}
Зависит от: {needs}
Можно менять:
- {scope}
- tests/{test}
Защищённые файлы: {protected}
Меняю старые тесты: {old_tests}

## Цель

{title}, чтобы инженер не считал руками.

## Готово, когда

- K1: результат верный | проверка: `{{python}} tests/{test}`

## Что уже есть

- Искал: perimeter в src
- Нашёл: готового нет
- Готовое: умножение и сложение есть в языке, библиотека не нужна

## Факты

- Ф1: площадь уже считается | источник: src/calc.py:1

## Догадки

- нет

## Карта связей

- Пишет: src/calc.py
- Читает: никто
- Может сломаться: расчёт площади

## Общий стык

нет

## Не делаю

Объём.

## Вопросы к человеку

нет
"""

REPORT = """# отчёт

## Что сделано

Добавлен расчёт периметра.

## Со слов агента, не проверено

нет

## Не сделано и риски

нет
"""


def sh(cwd, *args, ok=True, **kw):
    p = subprocess.run(args, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", **kw)
    if ok:
        assert p.returncode == 0, p.stdout
    return p


@pytest.fixture(autouse=True, scope="session")
def git_identity(tmp_path_factory):
    cfg = tmp_path_factory.mktemp("git") / "gitconfig"
    cfg.write_text("[user]\nname = T\nemail = t@example.com\n[init]\ndefaultBranch = main\n")
    os.environ["GIT_CONFIG_GLOBAL"] = str(cfg)


def make_raw(root):
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src/calc.py").write_text(CALC, "utf-8")
    (root / "tests/test_calc.py").write_text(TEST_CALC, "utf-8")
    (root / "tests/all.py").write_text(RUN_ALL, "utf-8")
    (root / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n", "utf-8")
    sh(root, "git", "init", "-q", "-b", "main")
    sh(root, "git", "add", "-A")
    sh(root, "git", "commit", "-q", "-m", "старт")
    return root


@pytest.fixture
def raw(tmp_path):
    """Обычный проект без MSCLI. Пробел и русские буквы в пути нарочно."""
    return make_raw(tmp_path / "мой проект")


def copy_project(master, target):
    """Готовый проект на новом месте: хуки и настройки записываются заново."""
    shutil.copytree(master, target, symlinks=True)
    cfg = json.loads((target / ".git/mscli/config.json").read_text("utf-8"))
    install.install_local(target, cfg["main"], cfg["key"])
    return project.Project(target)


@pytest.fixture(scope="session")
def masters(tmp_path_factory, git_identity):
    base = tmp_path_factory.mktemp("masters")
    bare = install.init(make_raw(base / "bare"), checks=[ALL], phrase=PHRASE, say=quiet)
    pr = copy_project(bare.root, base / "ready")
    tid = flow.new(pr, "Паспорт", plan.DOCS, install.template("plan-passport.md"))
    flow.approve_plan(pr, tid, PHRASE)
    flow.start(pr, tid, "claude", quiet)
    f = pr.worktree(tid) / "docs/PROJECT.md"
    f.write_text(re.sub(r"<заполнить[^>]*>", "заполнено", f.read_text("utf-8")), "utf-8")
    (pr.folder(tid) / "report.md").write_text(REPORT, "utf-8")
    save(pr, tid)
    flow.verify(pr, tid, quiet)
    flow.submit(pr, tid)
    flow.approve_pack(pr, flow.pack(pr, [], say=quiet), PHRASE, quiet)
    return bare.root, pr.root


@pytest.fixture
def bare(masters, tmp_path):
    """MSCLI стоит, паспорт ещё пуст."""
    return copy_project(masters[0], tmp_path / "мой проект")


@pytest.fixture
def pr(masters, tmp_path):
    """Проект с принятым паспортом: можно писать код."""
    return copy_project(masters[1], tmp_path / "мой проект")


def quiet(*_):
    pass


def save(pr, tid, msg="работа"):
    wt = pr.worktree(tid)
    sh(wt, "git", "add", "-A")
    return sh(wt, "git", "commit", "-q", "-m", msg, ok=False)


def write_plan(pr, tid, **kw):
    d = dict(tid=tid, title="Периметр", kind="код", area="периметр", risk="обычный", needs="нет", scope="src/perimeter.py",
             test="test_perimeter.py", protected="нет", old_tests="нет")
    d.update(kw)
    (pr.folder(tid) / "plan.md").write_text(PLAN.format(**d).replace("{{python}}", "{python}"), "utf-8")


def begin(pr, agent="claude", **kw):
    """Карточка с подписанным планом, взятая в работу."""
    tid = flow.new(pr, kw.get("title", "Периметр"))
    write_plan(pr, tid, **kw)
    flow.approve_plan(pr, tid, PHRASE)
    flow.start(pr, tid, agent, quiet)
    return tid


CODE = "def perimeter(a, b):\n    if a < 0 or b < 0:\n        raise ValueError('минус')\n    return 2 * (a + b)\n"
GOOD_TEST = ("import sys\nsys.path.insert(0, 'src')\nfrom perimeter import perimeter\n\n\n"
             "def test_value():\n    assert perimeter(2, 3) == 10\n    assert perimeter(0, 1) == 2\n    assert perimeter(1, 0) == 2\n\n\n"
             "def test_minus():\n    for a, b in ((-1, 1), (1, -1)):\n        try:\n            perimeter(a, b)\n        except ValueError:\n            continue\n        raise AssertionError\n")


def code(pr, tid, src=CODE, test=GOOD_TEST, name="perimeter"):
    wt = pr.worktree(tid)
    (wt / f"src/{name}.py").write_text(src, "utf-8")
    (wt / f"tests/test_{name}.py").write_text(test + RUN, "utf-8")
    (pr.folder(tid) / "report.md").write_text(REPORT, "utf-8")
    r = save(pr, tid)
    assert r.returncode == 0, r.stdout


def answer(findings=(), file="src/perimeter.py", line=4, quote="return 2 * (a + b)"):
    return "Вот отзыв.\n```json\n" + json.dumps({
        "checked": [{"criterion": "K1", "file": file, "line": line, "quote": quote, "why": "верно"}],
        "findings": list(findings)}, ensure_ascii=False) + "\n```\n"


def finish(pr, tid, by="codex", **kw):
    """Довести карточку до сдачи."""
    flow.verify(pr, tid, quiet)
    flow.review_add(pr, tid, by, answer(**kw))
    flow.submit(pr, tid)


def tip(pr):
    return pr.main_sha


__all__ = [n for n in dir() if not n.startswith("_")] + ["os"]
