"""Мастер настройки, один экран, MCP для всех агентов, потолок своего кода."""

import json
import subprocess
import sys

import pytest
from conftest import PHRASE, begin, code, make_raw, quiet, save, sh, write_plan

from mscli import flow, gate, install, kit, menu
from mscli.util import Stop


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """Чистый домашний каталог и человек, который отвечает по списку."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MSCLI_HOME", str(home))
    monkeypatch.setattr(kit, "find_agent", lambda a: "")
    monkeypatch.setattr(menu, "human", lambda: None)
    monkeypatch.setattr(install, "human", lambda: None)
    monkeypatch.setattr("getpass.getpass", lambda *_: PHRASE)
    answers = []
    monkeypatch.setattr("builtins.input", lambda text="": answers.pop(0))
    return home, answers


WORDS = ["Считать периметр помещения", "Инженер, руками", "10 из 10 примеров", "", ""]


def test_wizard_new_project(desk, tmp_path):
    home, answers = desk
    answers += ["1", *WORDS, "1 2"]
    pr = menu.wizard(tmp_path / "новый проект")
    assert not answers and pr.signed_state(pr.main_ref) == "" and flow.passport_problem(pr) == ""
    assert sh(pr.root, "git", "status", "--porcelain").stdout == ""
    assert "Считать периметр" in (pr.root / "docs/PROJECT.md").read_text("utf-8")
    assert kit.in_project(pr.root) == ["context7", "playwright"]
    assert "[mcp_servers.playwright]" in (pr.root / ".codex/config.toml").read_text("utf-8")
    agy = json.loads((pr.root / ".agents/mcp_config.json").read_text("utf-8"))["mcpServers"]
    assert agy["context7"] == {"serverUrl": "https://mcp.context7.com/mcp"}
    assert all((pr.root / f).exists() for f in kit.SKILLS)
    assert gate.run(pr.policy.checks[0]["run"], pr.root, 60)["ok"]  # проверкам уже есть что проверять
    assert kit.remembered()["tools"] == {"calc": ["context7", "playwright"]}  # в следующий раз достаточно Enter
    tid = flow.new(pr, "Периметр")  # карточка с кодом начинается сразу, отдельной карточки на паспорт нет
    write_plan(pr, tid)
    f = pr.folder(tid) / "plan.md"
    f.write_text(f.read_text("utf-8").replace("src/calc.py", "src/main.py"), "utf-8")
    flow.approve_plan(pr, tid, PHRASE)
    flow.start(pr, tid, "codex", quiet)


def test_wizard_existing_folder_keeps_secrets_out(desk, tmp_path):
    home, answers = desk
    root = tmp_path / "старый"
    (root / "calc").mkdir(parents=True)
    (root / "calc/a.py").write_text("x = 1\n" * 7000, "utf-8")
    (root / ".env").write_text("KEY=1\n", "utf-8")
    (root / "ключ бота.txt").write_text("1234567890:AA" + "b" * 33, "utf-8")
    answers += ["", "5", *WORDS, "0", "{python} calc/a.py"]
    pr = menu.wizard(root)
    files = sh(root, "git", "-c", "core.quotepath=off", "ls-files").stdout.split("\n")
    assert "calc/a.py" in files and ".env" not in files and "ключ бота.txt" not in files
    assert not (root / "src").exists() and not (root / ".mcp.json").exists()
    assert "| calc | calc/ |" in (root / "docs/PROJECT.md").read_text("utf-8")
    assert pr.policy.limits["code_lines"] == 8000  # уже 7000 строк, запас 10 %
    assert sh(root, "git", "status", "--porcelain").stdout == ""


def test_config_outside_git_is_not_touched(tmp_path):
    raw = make_raw(tmp_path / "p")
    (raw / ".mcp.json").write_text('{"mcpServers": {"мой": {"env": {"KEY": "1"}}}}', "utf-8")
    written, skipped = kit.add_project(raw, ["context7"])
    assert skipped == [".mcp.json"] and ".mcp.json" not in written and "context7" not in (raw / ".mcp.json").read_text("utf-8")
    (raw / ".codex/config.toml").write_text('model = "x"\n', "utf-8")
    sh(raw, "git", "add", ".codex/config.toml")
    kit.add_project(raw, ["context7", "playwright"], windows=True)
    text = (raw / ".codex/config.toml").read_text("utf-8")
    assert text.startswith('model = "x"') and 'args = ["/c", "npx", "-y", "@playwright/mcp@latest"]' in text
    kit.add_project(raw, ["context7"], windows=True)
    assert (raw / ".codex/config.toml").read_text("utf-8") == text  # повтор ничего не дублирует


def test_share_mcp_between_agents(desk, monkeypatch):
    home, _ = desk
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {
        "norms": {"type": "http", "url": "http://127.0.0.1:8765/mcp"},
        "bridge": {"command": "node", "args": ["C:\\bridge\\main.js"]},
        "closed": {"command": "x", "env": {"API_KEY": "тайна"}}}}), "utf-8")
    todo, by_hand = kit.gaps(agents=["claude", "codex", "antigravity"])
    assert {(a, n) for a, n, _ in todo} == {(a, n) for a in ("codex", "antigravity") for n in ("norms", "bridge")}
    assert by_hand == ["closed: нет у Codex, Antigravity"] and "тайна" not in str(todo)
    calls = []
    monkeypatch.setattr(kit, "find_agent", lambda a: a)
    monkeypatch.setattr(kit.subprocess, "run", lambda cmd, **_: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, b""))
    for a, n, s in todo:
        assert kit.share(a, n, s) == ""
    assert ["codex", "mcp", "add", "norms", "--url", "http://127.0.0.1:8765/mcp"] in calls
    assert ["codex", "mcp", "add", "bridge", "--", "node", "C:\\bridge\\main.js"] in calls
    agy = json.loads((home / ".gemini/config/mcp_config.json").read_text("utf-8"))["mcpServers"]
    assert agy["norms"] == {"serverUrl": "http://127.0.0.1:8765/mcp"} and agy["bridge"]["command"] == "node"


def test_code_ceiling(pr):
    """Код растёт сверх потолка только по плану, который подписал человек."""
    assert gate.code_lines(pr, pr.main_ref) == 2 and gate.code_ceiling(pr) == 0
    tid = begin(pr)
    code(pr, tid)
    pr.policy.limits["code_lines"] = 3
    plan = gate.load_plan(pr, tid, pr.branch(tid))
    bad = gate.diff_problems(pr, tid, pr.branch(tid), plan)
    assert any("потолке 3" in b for b in bad), bad
    plan.max_code = 100
    assert not gate.diff_problems(pr, tid, pr.branch(tid), plan)


def test_plan_must_name_ready_made(pr):
    tid = flow.new(pr, "Периметр")
    write_plan(pr, tid)
    f = pr.folder(tid) / "plan.md"
    f.write_text("\n".join(x for x in f.read_text("utf-8").splitlines() if "Готовое:" not in x), "utf-8")
    save(pr, tid)
    assert any("Готовое" in b for b in flow.read_plan(pr, tid)[1])


def test_screen_sign_and_answer(pr, desk):
    _, answers = desk
    answers += ["1", "Считать периметр помещения по двум сторонам, а если сторон больше двух, то по списку длин", "1", "0"]
    menu.screen(pr)
    (tid,) = [t for t, d in pr.read_state()["tasks"].items() if d["status"] == "план"]
    assert len(pr.task(tid)["title"]) <= 80 and "по списку длин" in (pr.folder(tid) / "plan.md").read_text("utf-8")
    write_plan(pr, tid)
    save(pr, tid)
    assert [w[:2] for w in menu.waiting(pr)] == [("план", tid)]
    answers += ["2", "0"]
    with pytest.MonkeyPatch.context() as m:
        m.setattr(flow, "human", lambda: None)
        m.setattr("mscli.project.human", lambda: None)
        menu.screen(pr)
    flow.start(pr, tid, "codex", quiet)
    flow.stuck(pr, tid, "Стороны в метрах или в миллиметрах?")
    answers += ["2", "В миллиметрах", "0"]
    menu.screen(pr)
    assert pr.task(tid)["status"] == "работа" and "В миллиметрах" in flow.brief(pr, tid)
    assert not answers


def test_open_any_on_second_computer(pr, desk, tmp_path, monkeypatch):
    clone = tmp_path / "клон"
    sh(tmp_path, "git", "clone", "-q", str(pr.root), str(clone))
    monkeypatch.chdir(clone)
    desk[1].append("0")
    menu.open_any()
    assert (clone / ".git/mscli/config.json").exists()


def test_no_command_without_terminal(pr):
    r = sh(pr.root, sys.executable, str(pr.home / "engine"), stdin=subprocess.DEVNULL)
    assert "approve" in r.stdout


def test_empty_request(pr):
    with pytest.raises(Stop):
        flow.new(pr, "  ")


# --- выбор папки: MSCLI не должен настроить сам себя --------------------------------

@pytest.fixture
def tool(tmp_path, monkeypatch):
    """Исходники MSCLI в своём git, запуск двойным щелчком из их папки."""
    own = make_raw(tmp_path / "MSCLI")
    monkeypatch.setattr(install, "tool_dir", lambda: own)
    monkeypatch.setattr(menu, "projects_dir", lambda: tmp_path / "Projects")
    monkeypatch.setattr(menu, "screen", lambda pr: None)
    monkeypatch.chdir(own)
    return own


def test_short_name_goes_to_projects_folder(desk, tool, tmp_path):
    """Введено одно название: раньше настраивалась папка самого MSCLI."""
    before = sh(tool, "git", "rev-parse", "HEAD").stdout
    desk[1].extend(["Project 2", "", "1", *WORDS, "0"])
    menu.open_any()
    assert not desk[1] and (tmp_path / "Projects/Project 2/.mscli/policy.json").exists()
    assert sh(tool, "git", "rev-parse", "HEAD").stdout == before
    assert sh(tool, "git", "status", "--porcelain").stdout == "" and not (tool / ".git/mscli").exists()


def test_tool_folder_is_refused(desk, tool, tmp_path):
    for text in (str(tool), str(tool / "внутри"), f'"{tool}"', str(tmp_path / "Projects/../MSCLI/x")):
        desk[1].append(text)
        with pytest.raises(Stop, match="самого MSCLI"):
            menu.open_any()
    for folder in (tool, tool / "src"):
        with pytest.raises(Stop, match="самого MSCLI"):
            install.init(folder, phrase=PHRASE)
        with pytest.raises(Stop, match="самого MSCLI"):
            menu.wizard(folder)
    assert not (tool / "внутри").exists() and sh(tool, "git", "status", "--porcelain").stdout == ""


def test_empty_answer_and_refusal_create_nothing(desk, tool, tmp_path):
    for answers in ([""], ["новый", "н"]):
        desk[1].extend(answers)
        with pytest.raises(Stop):
            menu.open_any()
    assert not (tmp_path / "Projects").exists()


def test_folder_inside_another_project_is_asked_about(desk, raw):
    desk[1].append("")
    with pytest.raises(Stop, match="внутри чужого проекта"):
        menu.wizard(raw / "src")
    assert not (raw / ".mscli").exists()


def test_tool_dir_only_for_sources(monkeypatch, tmp_path):
    assert (install.tool_dir() / "src/mscli/install.py").exists()
    monkeypatch.setattr(install, "package_dir", lambda: tmp_path / ".mscli/engine/mscli")
    assert install.tool_dir() is None
