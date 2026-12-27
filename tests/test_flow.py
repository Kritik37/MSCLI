"""Полный путь и главное обещание: пропущенный шаг не пускает дальше."""

import json

import pytest
from conftest import (ALL, RUN, CODE, GOOD_TEST, PHRASE, answer, begin, code, finish, quiet, save, sh, tip, write_plan)

from mscli import flow, gate, plan
from mscli.util import Stop


def stop(fn, *a, **kw):
    with pytest.raises(Stop) as e:
        fn(*a, **kw)
    return str(e.value)


def test_full_path(pr):
    tid = begin(pr)
    code(pr, tid)
    before = tip(pr)
    finish(pr, tid)
    pid = flow.pack(pr, [], say=quiet)
    assert tip(pr) == before  # пакет собран, но без подписи ничего не сдвинулось
    card = flow.pack_card(flow.manifest_of(pr, pid))
    assert "заметили" in card and "Скептик codex" in card
    flow.approve_pack(pr, pid, PHRASE, quiet)
    assert (pr.root / "src/perimeter.py").read_text("utf-8") == CODE
    assert pr.signed_state(pr.main_ref) == "" and tid in pr.landed()
    assert not pr.worktree(tid).exists() and not pr.worktree(pid).exists()
    assert sh(pr.root, "git", "status", "--porcelain").stdout == ""


def test_code_waits_for_passport(bare):
    tid = flow.new(bare, "Периметр")
    write_plan(bare, tid)
    flow.approve_plan(bare, tid, PHRASE)
    assert "паспорт проекта" in stop(flow.start, bare, tid, "claude", quiet)


def test_empty_plan_not_signed(pr):
    tid = flow.new(pr, "Периметр")
    text = stop(flow.approve_plan, pr, tid, PHRASE)
    assert "незаполненные места" in text and "не похож на файл" in text


def test_start_needs_signature(pr):
    tid = flow.new(pr, "Периметр")
    write_plan(pr, tid)
    assert "план не подписан" in stop(flow.start, pr, tid, "claude", quiet)


def test_plan_edit_burns_signature(pr):
    tid = begin(pr)
    f = pr.folder(tid) / "plan.md"
    f.write_text(f.read_text("utf-8").replace("- src/perimeter.py", "- src/**"), "utf-8")
    save(pr, tid)
    (pr.worktree(tid) / "src/perimeter.py").write_text(CODE, "utf-8")
    assert "подпись сгорела" in save(pr, tid).stdout
    sh(pr.worktree(tid), "git", "commit", "-qnm", "в обход")
    assert "подпись сгорела" in stop(flow.verify, pr, tid, quiet)


def test_wrong_phrase_is_not_a_signature(pr):
    tid = flow.new(pr, "Периметр")
    write_plan(pr, tid)
    flow.approve_plan(pr, tid, "угадал агент фразу")
    assert "подпись плана неверна" in stop(flow.start, pr, tid, "claude", quiet)


def test_commit_before_plan(pr):
    tid = flow.new(pr, "Периметр")
    (pr.worktree(tid) / "src/perimeter.py").write_text(CODE, "utf-8")
    assert "код до подписи плана" in save(pr, tid).stdout


def test_commit_outside_scope(pr):
    tid = begin(pr)
    (pr.worktree(tid) / "src/calc.py").write_text("# чужое\n", "utf-8")
    assert "вне подписанного плана" in save(pr, tid).stdout


def test_bypassed_commit_is_caught_later(pr):
    tid = begin(pr)
    code(pr, tid)
    (pr.worktree(tid) / "src/calc.py").write_text("def area(a, b):\n    return b * a\n", "utf-8")
    sh(pr.worktree(tid), "git", "commit", "-qanm", "в обход")
    assert "src/calc.py: вне" in stop(flow.verify, pr, tid, quiet)


def test_submit_needs_every_step(pr):
    tid = begin(pr)
    code(pr, tid)
    text = stop(flow.submit, pr, tid)
    assert "проверка ещё не запускалась" in text and "нет отзыва Скептика" in text
    flow.verify(pr, tid, quiet)
    assert "нет отзыва Скептика" in stop(flow.submit, pr, tid)
    flow.review_add(pr, tid, "codex", answer())
    flow.submit(pr, tid)


def test_code_change_after_checks(pr):
    tid = begin(pr)
    code(pr, tid)
    flow.verify(pr, tid, quiet)
    flow.review_add(pr, tid, "codex", answer())
    code(pr, tid, CODE + "\n\nX = 1\n")
    text = stop(flow.submit, pr, tid)
    assert "код изменился после проверки" in text and "нет отзыва Скептика на текущий код" in text


def test_red_test(pr):
    tid = begin(pr)
    code(pr, tid, CODE.replace("2 *", "3 *"))
    assert "K1 не выполнено" in stop(flow.verify, pr, tid, quiet)


def test_fake_test_is_caught_by_revert(pr):
    tid = begin(pr)
    code(pr, tid, test="def test_ok():\n    assert 2 + 2 == 4\n")
    assert "тесты её не проверяют" in stop(flow.verify, pr, tid, quiet)
    assert (pr.worktree(tid) / "src/perimeter.py").read_text("utf-8") == CODE
    assert sh(pr.worktree(tid), "git", "status", "--porcelain").stdout == ""


def test_weak_test_is_caught_by_mutants(pr):
    tid = begin(pr)
    weak = "import sys\nsys.path.insert(0, 'src')\nfrom perimeter import perimeter\n\n\ndef test_v():\n    assert perimeter(2, 3) is not None\n"
    code(pr, tid, test=weak)
    assert "поломок" in stop(flow.verify, pr, tid, quiet)


def test_forged_evidence_dies_at_pack(pr):
    """Агент вписал себе зелёную проверку руками: сборка пакета проверяет заново."""
    tid = begin(pr)
    code(pr, tid, test="def test_ok():\n    assert True\n")
    ref = pr.branch(tid)
    ev = {"task": tid, "code": pr.code_hash(ref), "problems": [], "checks": [], "criteria": []}
    (pr.folder(tid) / "evidence.json").write_text(json.dumps(ev), "utf-8")
    save(pr, tid)
    flow.review_add(pr, tid, "codex", answer())
    flow.submit(pr, tid)
    assert "тесты её не проверяют" in stop(flow.pack, pr, [], say=quiet)
    assert pr.read_state()["packs"] == {}


def test_old_test_cannot_be_weakened(pr):
    tid = begin(pr, scope="src/perimeter.py\n- tests/test_calc.py")
    code(pr, tid)
    f = pr.worktree(tid) / "tests/test_calc.py"
    f.write_text(f.read_text("utf-8").replace("== 6", "> 0"), "utf-8")
    save(pr, tid)
    assert "в старом тесте" in stop(flow.verify, pr, tid, quiet)


def test_protected_file(pr):
    tid = flow.new(pr, "Правила")
    write_plan(pr, tid, scope=".mscli/policy.json")
    assert "защищён" in stop(flow.approve_plan, pr, tid, PHRASE)


def test_policy_in_branch_has_no_effect(pr):
    tid = begin(pr)
    code(pr, tid, test="def test_ok():\n    assert True\n")
    f = pr.worktree(tid) / ".mscli/policy.json"
    f.write_text(f.read_text("utf-8").replace('"min_killed": 0.5', '"min_killed": 0'), "utf-8")
    sh(pr.worktree(tid), "git", "commit", "-qanm", "ослабил правила")
    assert ".mscli/policy.json" in stop(flow.verify, pr, tid, quiet)


def test_secret_and_copy(pr):
    tid = begin(pr, scope="src/**")
    (pr.worktree(tid) / "src/perimeter.py").write_text("T = 'ghp_" + "a" * 36 + "'\n", "utf-8")
    assert "токен GitHub" in save(pr, tid).stdout
    code(pr, tid)
    (pr.worktree(tid) / "src/perimeter_v2_final.py").write_text(CODE, "utf-8")
    save(pr, tid)
    assert "похоже на копию" in stop(flow.verify, pr, tid, quiet)


def test_big_diff(pr):
    tid = begin(pr)
    code(pr, tid, CODE + "".join(f"\nA{i} = {i}\n" for i in range(300)))
    assert "разрежьте карточку" in stop(flow.verify, pr, tid, quiet)


def test_review_quote_must_be_real(pr):
    tid = begin(pr)
    code(pr, tid)
    flow.verify(pr, tid, quiet)
    assert "цитаты" in stop(flow.review_add, pr, tid, "codex", answer(quote="return a + b + a + b"))
    assert "нет строки" in stop(flow.review_add, pr, tid, "codex", answer(line=400))


def finding(sev="stop"):
    return {"severity": sev, "file": "src/perimeter.py", "line": 2, "quote": "if a < 0 or b < 0:", "claim": "ноль проходит"}


def test_skeptic_stop_then_human(pr):
    tid = begin(pr)
    code(pr, tid)
    flow.verify(pr, tid, quiet)
    flow.review_add(pr, tid, "codex", answer([finding()]))
    assert "ноль проходит" in stop(flow.submit, pr, tid)
    code(pr, tid, CODE + "\n\nB = 2\n")
    flow.verify(pr, tid, quiet)
    assert "проверка исправлений" in flow.review_prompt(pr, tid)
    flow.review_add(pr, tid, "codex", answer([finding()]))
    code(pr, tid, CODE + "\n\nB = 3\n")
    flow.verify(pr, tid, quiet)
    assert "решает человек" in stop(flow.review_prompt, pr, tid)
    assert "ВЫ: решить спор" in flow.status(pr)
    flow.approve_verdict(pr, tid, PHRASE)
    flow.submit(pr, tid)


def test_high_risk_needs_two_models(pr):
    tid = begin(pr, risk="высокий")
    code(pr, tid)
    flow.verify(pr, tid, quiet)
    flow.review_add(pr, tid, "codex", answer())
    flow.review_add(pr, tid, "codex", answer())
    assert "нужно 2 отзыва" in stop(flow.submit, pr, tid)
    flow.review_add(pr, tid, "claude", answer())
    flow.submit(pr, tid)


def test_review_run_is_separate_process(pr, tmp_path):
    """Скептик получает задание на вход отдельным процессом и не может ничего менять."""
    good, bad = tmp_path / "good.py", tmp_path / "bad.py"
    good.write_text(f"import sys\nt = sys.stdin.buffer.read().decode('utf-8')\nassert 'Ты Скептик' in t\n"
                    f"sys.stdout.buffer.write({answer()!r}.encode('utf-8'))\n", "utf-8")
    bad.write_text("open('src/calc.py', 'a').write('#')\n", "utf-8")
    tid = begin(pr)
    code(pr, tid)
    flow.verify(pr, tid, quiet)
    pol = pr.policy
    pol.review["reviewers"] = {"good": f'{{python}} "{good}"', "bad": f'{{python}} "{bad}"'}
    type(pr).policy = property(lambda self: pol)
    try:
        assert "изменил файлы" in stop(flow.review_run, pr, tid, "bad", quiet)
        sh(pr.worktree(tid), "git", "checkout", "--", ".")
        assert flow.review_run(pr, tid, "good", quiet)["clean_context"] is True
    finally:
        from mscli import policy
        type(pr).policy = property(lambda self: policy.load(self.root, self.main_sha))


def test_two_agents(pr):
    a = begin(pr, "claude")
    b = flow.new(pr, "Объём")
    write_plan(pr, b, title="Объём", area="объём", test="test_volume.py", scope="src/**")
    flow.approve_plan(pr, b, PHRASE)
    assert "общие файлы" in stop(flow.start, pr, b, "codex", quiet)
    write_plan(pr, b, title="Объём", area="Периметр", test="test_volume.py", scope="src/volume.py")
    flow.approve_plan(pr, b, PHRASE)
    assert "модуль" in stop(flow.start, pr, b, "codex", quiet)
    write_plan(pr, b, title="Объём", area="объём", test="test_volume.py", scope="src/volume.py")
    flow.approve_plan(pr, b, PHRASE)
    flow.start(pr, b, "codex", quiet)
    assert "держит claude" in stop(flow.start, pr, a, "codex", quiet)
    assert f"{a} (работа) меняет src/perimeter.py" in flow.brief(pr, b)
    code(pr, a)
    vol = "def volume(a, b, c):\n    return a * b * c\n"
    vt = "import sys\nsys.path.insert(0, 'src')\nfrom volume import volume\n\n\ndef test_v():\n    assert volume(2, 3, 4) == 24\n"
    code(pr, b, vol, vt, "volume")
    finish(pr, a)
    finish(pr, b, by="claude", file="src/volume.py", line=2, quote="return a * b * c")
    pid = flow.pack(pr, [], say=quiet)
    assert len(flow.manifest_of(pr, pid)["tasks"]) == 2
    flow.approve_pack(pr, pid, PHRASE, quiet)
    assert (pr.root / "src/volume.py").exists() and (pr.root / "src/perimeter.py").exists()


def test_together_red_even_if_each_green(pr):
    """Каждая карточка зелёная сама по себе, вместе ломают общую проверку."""
    guard = "import pathlib\n\n\ndef test_one():\n    assert len(list(pathlib.Path('src').glob('x_*.py'))) < 2\n"
    ids = []
    for n in ("one", "two"):
        tid = begin(pr, title=n, area=n, scope=f"src/x_{n}.py\n- tests/test_guard_{n}.py", test=f"test_x_{n}.py")
        (pr.worktree(tid) / f"tests/test_guard_{n}.py").write_text(guard + RUN, "utf-8")
        code(pr, tid, "def f():\n    return 5\n", f"import sys\nsys.path.insert(0, 'src')\nfrom x_{n} import f\n\n\ndef test_f():\n    assert f() == 5\n", f"x_{n}")
        finish(pr, tid, file=f"src/x_{n}.py", line=2, quote="return 5")
        ids.append(tid)
    assert "красная на общем коде" in stop(flow.pack, pr, ids, say=quiet)
    assert flow.pack(pr, ids[:1], say=quiet)


def test_dependency_waits_for_landing(pr):
    a = begin(pr)
    b = flow.new(pr, "Объём")
    write_plan(pr, b, title="Объём", area="объём", test="test_volume.py", scope="src/volume.py", needs=a)
    flow.approve_plan(pr, b, PHRASE)
    assert f"ждёт: {a}" in stop(flow.start, pr, b, "codex", quiet)
    code(pr, a)
    finish(pr, a)
    assert f"ждёт: {a}" in stop(flow.start, pr, b, "codex", quiet)
    flow.approve_pack(pr, flow.pack(pr, [], say=quiet), PHRASE, quiet)
    flow.start(pr, b, "codex", quiet)
    assert (pr.worktree(b) / "src/perimeter.py").exists()


def test_too_many_cards(pr):
    for i in range(3):
        flow.new(pr, f"Карточка {i}")
    assert "предел 3" in stop(flow.new, pr, "Четвёртая")


def test_stuck_and_drop(pr):
    tid = begin(pr)
    assert "целой фразой" in stop(flow.stuck, pr, tid, "нет")
    flow.stuck(pr, tid, "тест требует невозможного: площадь и периметр равны")
    assert "ВЫ: решить вопрос" in flow.status(pr)
    assert "застряла" in stop(flow.verify, pr, tid, quiet)
    assert flow.drop(pr, tid) == f"dropped/{tid}"
    assert sh(pr.root, "git", "rev-parse", f"dropped/{tid}").returncode == 0
    assert flow.new(pr, "Следующая") != tid


def test_small_card(pr):
    tid = flow.new(pr, "Опечатка", "мелочь")
    text = (pr.folder(tid) / "plan.md").read_text("utf-8")
    for a, b in (("<заполнить: файл>", "src/calc.py"), ("<заполнить: команда>", ALL),
                 ("<заполнить>", "комментарий")):
        text = text.replace(a, b)
    (pr.folder(tid) / "plan.md").write_text(text, "utf-8")
    flow.start(pr, tid, "claude", quiet)
    f = pr.worktree(tid) / "src/calc.py"
    f.write_text("# Площадь\n" + f.read_text("utf-8"), "utf-8")
    save(pr, tid)
    flow.verify(pr, tid, quiet)
    flow.submit(pr, tid)
    flow.approve_pack(pr, flow.pack(pr, [], say=quiet), PHRASE, quiet)
    tid = flow.new(pr, "Не мелочь", "мелочь")
    (pr.folder(tid) / "plan.md").write_text(text, "utf-8")
    flow.start(pr, tid, "claude", quiet)
    (pr.worktree(tid) / "src/calc.py").write_text("\n".join(f"A{i} = {i}" for i in range(40)) + "\n", "utf-8")
    save(pr, tid)
    assert "при пределе 20" in stop(flow.verify, pr, tid, quiet)


def test_docs_card_cannot_hide_code(pr):
    tid = flow.new(pr, "Описание", "документы")
    write_plan(pr, tid, kind="документы")
    flow.approve_plan(pr, tid, PHRASE)
    flow.start(pr, tid, "claude", quiet)
    code(pr, tid)
    assert "это не документ" in stop(flow.verify, pr, tid, quiet)


def test_rules_file_stays_short(pr):
    tid = begin(pr, protected="AGENTS.md")
    code(pr, tid)
    f = pr.worktree(tid) / "AGENTS.md"
    f.write_text(f.read_text("utf-8").replace("<!-- mscli:end -->", "".join(f"{i}. ещё правило\n" for i in range(11, 30)) + "<!-- mscli:end -->"), "utf-8")
    save(pr, tid)
    assert "правил 29" in stop(flow.verify, pr, tid, quiet)


@pytest.mark.parametrize("change, expect", [
    (("источник: src/calc.py:1", "источник: src/нет.py:1"), "в проекте нет"),
    (("источник: src/calc.py:1", "источник: src/calc.py:99"), "нет строки 99"),
    (("| источник: src/calc.py:1", ""), "факт без источника"),
    (("Оценка, мин: 20", "Оценка, мин: 120"), "разрежьте"),
    (("- src/perimeter.py", "- **"), "весь проект"),
    (("- нет\n\n## Карта", "- Д1: наверно так\n\n## Карта"), "как проверю"),
    (("- Читает: никто\n", ""), "Читает"),
    (("## Вопросы к человеку\n\nнет", "## Вопросы к человеку\n\nкакой допуск?"), "открытые вопросы"),
    (("`{python} tests/test_perimeter.py`", "глазами"), "нужна команда"),
])
def test_plan_checks(pr, change, expect):
    tid = flow.new(pr, "Периметр")
    write_plan(pr, tid)
    f = pr.folder(tid) / "plan.md"
    text = f.read_text("utf-8")
    assert change[0] in text
    f.write_text(text.replace(*change), "utf-8")
    assert expect in stop(flow.approve_plan, pr, tid, PHRASE)


def test_hung_mutant_is_not_a_catch(pr, monkeypatch):
    tid = begin(pr)
    code(pr, tid)
    real = gate.run

    def slow(cmd, wt, *a, **k):
        r = real(cmd, wt, *a, **k)
        return {**r, "timeout": True} if list(pr.home.glob("broken-*.json")) else r
    monkeypatch.setattr(gate, "run", slow)
    assert "тесты её не проверяют" in stop(flow.verify, pr, tid, quiet)


def test_templates_parse(pr):
    for name in ("plan.md", "plan-small.md", "plan-passport.md"):
        from mscli.install import template
        p = plan.parse(template(name).replace("{{KIND}}", "код"))
        assert p.criteria and p.scope, name
    assert GOOD_TEST
