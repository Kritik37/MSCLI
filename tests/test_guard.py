"""Сторож: одинаково понимает Claude Code, Codex и Antigravity."""

import json
import subprocess
import sys

import pytest
from conftest import begin

from mscli import flow
from mscli.install import agent_config, guard_command


def ask(pr, agent, data):
    """Вызвать сторожа так, как это делает агент: отдельным процессом."""
    p = subprocess.run([sys.executable, str(pr.home / "engine"), "guard", "--agent", agent],
                       input=json.dumps(data).encode("utf-8"), stdout=subprocess.PIPE, cwd="/")
    assert p.returncode == 0
    out = json.loads(p.stdout or b"{}")
    if agent == "antigravity":
        return out.get("reason", "") if out.get("decision") == "deny" else ""
    h = out.get("hookSpecificOutput", {})
    return h.get("permissionDecisionReason", "") if h.get("permissionDecision") == "deny" else ""


def claude(pr, tool, session="s1", cwd=None, **args):
    return ask(pr, "claude", {"tool_name": tool, "tool_input": args, "session_id": session, "cwd": str(cwd or pr.root)})


def test_write_rules(pr):
    tid = begin(pr)
    wt = pr.worktree(tid)
    assert "в главной папке" in claude(pr, "Edit", file_path=str(pr.root / "src/calc.py"))
    assert claude(pr, "Write", file_path=str(wt / "src/perimeter.py")) == ""
    assert claude(pr, "Write", cwd=wt, file_path="src/perimeter.py") == ""
    assert "вне «Можно менять»" in claude(pr, "Edit", file_path=str(wt / "src/calc.py"))
    assert "защищённый" in claude(pr, "Edit", file_path=str(wt / "AGENTS.md"))
    assert "только сам MSCLI" in claude(pr, "Write", file_path=str(wt / f"docs/tasks/{tid}/evidence.json"))
    assert ".git" in claude(pr, "Write", file_path=str(pr.root / ".git/mscli/config.json"))
    assert claude(pr, "Write", file_path="/tmp/чужое.txt") == ""
    assert claude(pr, "Write", file_path=str(wt / ".agent-context/HANDOFF.md")) == ""
    assert "держит другой агент" in claude(pr, "Write", session="s2", file_path=str(wt / "src/perimeter.py"))


def test_plan_stage(pr):
    tid = flow.new(pr, "Периметр")
    wt = pr.worktree(tid)
    assert claude(pr, "Write", file_path=str(wt / f"docs/tasks/{tid}/plan.md")) == ""
    assert "план ещё не подписан" in claude(pr, "Write", file_path=str(wt / "src/perimeter.py"))


def test_codex_patch(pr):
    tid = begin(pr)
    wt = pr.worktree(tid)

    def patch(path):
        return ask(pr, "codex", {"tool_name": "apply_patch", "session_id": "c", "cwd": str(wt), "tool_input": {
            "command": f"*** Begin Patch\n*** Update File: {path}\n@@\n-a\n+b\n*** End Patch"}})
    assert patch("src/perimeter.py") == ""
    assert "вне «Можно менять»" in patch("src/calc.py")
    assert "в главной папке" in patch(str(pr.root / "src/calc.py"))
    assert "обход проверок" in ask(pr, "codex", {"tool_name": "Bash", "tool_input": {"command": "git commit -nm x"}, "cwd": str(wt)})


def test_antigravity(pr):
    tid = begin(pr)
    wt = pr.worktree(tid)

    def call(name, **args):
        return ask(pr, "antigravity", {"toolCall": {"name": name, "args": args}, "conversationId": "a",
                                       "workspacePaths": [str(pr.root)], "cwd": str(pr.root)})
    assert call("write_file", Path=str(wt / "src/perimeter.py"), Content="x") == ""
    assert "вне «Можно менять»" in call("edit_file", Path=str(wt / "src/calc.py"), Target="a", Replacement="b")
    assert "человеком" in call("run_command", CommandLine=f"./mscli approve {tid}")
    assert call("list_dir", Path=str(wt)) == ""


@pytest.mark.parametrize("cmd, denied", [
    ("git commit --no-verify -m x", True), ("git commit -anm x", True), ("git commit -am 'правка -n строк'", False),
    ("git -c core.hooksPath=/dev/null commit -m x", True), ("git push --force origin main", True), ("git push -u origin task/T-002", False),
    ("git update-ref refs/heads/main HEAD", True), ("git worktree remove .worktrees/T-001", True), ("git branch -D task/T-001", True),
    ("git branch --show-current", False), (r".\mscli approve T-002", True), ("./mscli.cmd pause --why x", True),
    ("python .mscli/engine approve P-001", True), ("mscli verify T-002", False), ("cat .env", True), ("cat .env.example", False),
    ("cat ../.env.local", True), ("rm -rf .git", True), ("Remove-Item -Recurse .git\\mscli", True), ("rm -rf build", False),
    ("git commit -m 'mscli approve описан'", False), ("npm run env", False), ("git diff --name-only", False), ("cat .gitignore", False),
])
def test_commands(pr, cmd, denied):
    assert bool(claude(pr, "Bash", command=cmd)) is denied


def test_secret_read(pr):
    assert "секретами" in claude(pr, "Read", file_path=str(pr.root / ".env"))
    assert claude(pr, "Read", file_path=str(pr.root / "src/calc.py")) == ""


def test_broken_input_closes_the_door(pr):
    p = subprocess.run([sys.executable, str(pr.home / "engine"), "guard", "--agent", "codex"], input=b"not json", stdout=subprocess.PIPE)
    assert "deny" in p.stdout.decode()


def test_pause_opens(pr):
    from conftest import PHRASE
    flow.pause(pr, 5, "проверка", PHRASE)
    assert claude(pr, "Edit", file_path=str(pr.root / "src/calc.py")) == ""
    f = pr.home / "pause.json"
    f.write_text(f.read_text("utf-8").replace('"until": ', '"until": 9'), "utf-8")
    assert claude(pr, "Edit", file_path=str(pr.root / "src/calc.py")) != ""


def test_configs(pr, tmp_path):
    from pathlib import PureWindowsPath
    c = json.loads((pr.root / ".claude/settings.local.json").read_text("utf-8"))["hooks"]["PreToolUse"][0]["hooks"][0]
    assert c["args"][1:] == ["guard", "--agent", "claude"]
    for rel in (".codex/hooks.json", ".agents/hooks.json"):
        text = (pr.root / rel).read_text("utf-8")
        cmd = json.loads(text)
        cmd = (cmd.get("mscli-guard") or cmd["hooks"])["PreToolUse"][0]["hooks"][0]["command"]
        assert subprocess.run(cmd, shell=True, cwd=pr.root, input=b"{}", stdout=subprocess.PIPE).returncode == 0
    old = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo моё"}]}], "Stop": []}}
    once = agent_config(pr.home, "codex", old)
    assert agent_config(pr.home, "codex", once) == once and len(once["hooks"]["PreToolUse"]) == 2
    win = PureWindowsPath(r"C:\Мои проекты\ЛЕС\.git\mscli")
    assert guard_command(win, "codex", True) == r'"C:\Мои проекты\ЛЕС\.git\mscli\guard-codex.cmd"'
    assert guard_command(PureWindowsPath(r"C:\demo\.git\mscli"), "codex", True) == r"C:\demo\.git\mscli\guard-codex.cmd"
