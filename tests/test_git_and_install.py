"""Главная ветка, хуки, установка в чужой проект, второй компьютер."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ALL, CODE, PHRASE, begin, code, finish, quiet, sh, tip

from mscli import flow, install, sign
from mscli.project import Project
from mscli.util import Stop, overlap


MSCLI = "mscli.cmd" if os.name == "nt" else "./mscli"


def test_rfc8032():
    for seed, pub, msg, sig in (
        ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
         "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
         "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
        ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
         "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
         "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00")):
        s, m = bytes.fromhex(seed), bytes.fromhex(msg)
        assert sign.public(s).hex() == pub and sign.sign_bytes(s, m).hex() == sig
        assert sign.verify_bytes(bytes.fromhex(pub), m, bytes.fromhex(sig))
        assert not sign.verify_bytes(bytes.fromhex(pub), m + b"x", bytes.fromhex(sig))
        assert not sign.verify_bytes(bytes.fromhex(pub), m, bytes([1]) + bytes.fromhex(sig)[1:])


def test_main_is_closed(pr):
    before = tip(pr)
    f = pr.root / "src/calc.py"
    f.write_text("# прямо в main\n", "utf-8")
    r = sh(pr.root, "git", "commit", "-qam", "x", ok=False)
    assert r.returncode and "напрямую не сохраняем" in r.stdout
    r = sh(pr.root, "git", "commit", "--no-verify", "-qam", "x", ok=False)  # второй замок: сама ветка
    assert r.returncode and "только то, что подписал человек" in r.stdout and tip(pr) == before
    sh(pr.root, "git", "checkout", "--", ".")
    tid = begin(pr)
    code(pr, tid)
    for cmd in (["merge", "-q", pr.branch(tid)], ["reset", "-q", "--hard", pr.branch(tid)],
                ["update-ref", "refs/heads/main", pr.branch(tid)], ["reset", "-q", "--hard", "main~1"],
                ["update-ref", "-d", "refs/heads/main"]):
        assert sh(pr.root, "git", *cmd, ok=False).returncode, cmd
        assert tip(pr) == before, cmd
        sh(pr.root, "git", "reset", "-q", "--hard", "main", ok=False)


def test_bypass_with_config_is_visible_and_blocks_work(pr):
    (pr.root / "src/calc.py").write_text("X = 1\n", "utf-8")
    sh(pr.root, "git", "-c", "core.hooksPath=/dev/null", "commit", "-qam", "в обход всего")
    pr = Project(pr.root)
    assert "БЕЗ ПОДПИСИ" in flow.status(pr)
    with pytest.raises(Stop, match="не подписана"):
        flow.new(pr, "Дальше")
    with pytest.raises(Stop, match="сдвинута мимо"):
        flow.pack(pr, [], say=quiet)
    (pr.root / "src/calc.py").write_text("def area(a, b):\n    return a * b\n", "utf-8")
    sh(pr.root, "git", "-c", "core.hooksPath=/dev/null", "commit", "-qam", "вернул")
    assert "подписана" in flow.status(Project(pr.root))  # код снова тот, что подписан


def test_adopt_github_merge(pr, tmp_path):
    """Слили кнопкой на GitHub: pull не проходит, пока человек не принял."""
    hub, other = tmp_path / "hub.git", tmp_path / "other"
    sh(pr.root, "git", "init", "-q", "--bare", "-b", "main", str(hub))
    sh(pr.root, "git", "remote", "add", "origin", str(hub))
    sh(pr.root, "git", "push", "-q", "-u", "origin", "main")
    sh(tmp_path, "git", "clone", "-q", str(hub), str(other))
    (other / "src/extra.py").write_text("Y = 2\n", "utf-8")
    sh(other, "git", "add", "-A")
    sh(other, "git", "commit", "-qm", "кнопка Merge")
    sh(other, "git", "push", "-q")
    r = sh(pr.root, "git", "pull", "-q", "--ff-only", ok=False)
    assert r.returncode and "--adopt --from origin/main" in r.stdout
    pid = flow.pack(pr, [], adopt=True, from_ref="origin/main", say=quiet)
    flow.approve_pack(pr, pid, PHRASE, quiet)
    assert (pr.root / "src/extra.py").exists()
    sh(pr.root, "git", "push", "-q", "origin", "main")
    # второй компьютер: свежий клон, те же правила, подписанное принимается через обычный pull
    second = install.install(other)
    assert second.key == pr.key
    sh(other, "git", "pull", "-q", "--ff-only")
    assert second.signed_state("main") == ""


def test_push_unsigned(pr, tmp_path):
    hub = tmp_path / "hub.git"
    sh(pr.root, "git", "init", "-q", "--bare", str(hub))
    sh(pr.root, "git", "remote", "add", "origin", str(hub))
    sh(pr.root, "git", "push", "-q", "origin", "main")
    tid = begin(pr)
    code(pr, tid)
    sh(pr.root, "git", "push", "-q", "origin", pr.branch(tid))
    r = sh(pr.root, "git", "push", "-q", "origin", f"{pr.branch(tid)}:main", ok=False)
    assert r.returncode and "подписал человек" in r.stdout


def test_stale_pack(pr):
    tid = begin(pr)
    code(pr, tid)
    finish(pr, tid)
    pid = flow.pack(pr, [], say=quiet)
    (pr.worktree(pid) / "src/calc.py").write_text("# подмена\n", "utf-8")
    sh(pr.worktree(pid), "git", "commit", "--no-verify", "-qam", "подмена")
    with pytest.raises(Stop, match="изменился после проверки"):
        flow.approve_pack(pr, pid, PHRASE, quiet)


def test_wrong_phrase_does_not_land(pr):
    tid = begin(pr)
    code(pr, tid)
    finish(pr, tid)
    before, pid = tip(pr), flow.pack(pr, [], say=quiet)
    with pytest.raises(Stop, match="подпись выпуска"):
        flow.approve_pack(pr, pid, "агент угадывает", quiet)
    assert tip(pr) == before


def test_existing_project_is_kept(raw):
    """Чужие правила, хуки и незакоммиченные правки остаются на месте."""
    (raw / "AGENTS.md").write_text("# Мои правила\n\n1. Сметы не трогать.\n", "utf-8")
    (raw / "CLAUDE.md").write_text("Отвечай по-русски.\n", "utf-8")
    (raw / ".githooks").mkdir()
    hook = raw / ".githooks/commit-msg"
    hook.write_text("#!/bin/sh\ngrep -q плохо \"$1\" && exit 1\nexit 0\n", "utf-8")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
    sh(raw, "git", "add", "-A")
    sh(raw, "git", "commit", "-qm", "моё")
    sh(raw, "git", "config", "core.hooksPath", ".githooks")
    (raw / "src/calc.py").write_text("# не сохранено\n", "utf-8")
    (raw / "черновик.txt").write_text("x", "utf-8")
    pr = install.init(raw, checks=[ALL], phrase=PHRASE, say=quiet)
    text = (raw / "AGENTS.md").read_text("utf-8")
    assert "Сметы не трогать" in text and "mscli status" in text
    assert "@AGENTS.md" in (raw / "CLAUDE.md").read_text("utf-8") and "по-русски" in (raw / "CLAUDE.md").read_text("utf-8")
    left = sh(raw, "git", "-c", "core.quotepath=off", "status", "--porcelain").stdout.split("\n")
    assert sorted(x for x in left if x) == [" M src/calc.py", "?? черновик.txt"]
    tid = flow.new(pr, "Проба")
    (pr.folder(tid) / "заметка.md").write_text("x", "utf-8")
    sh(pr.worktree(tid), "git", "add", "-A")
    assert sh(pr.worktree(tid), "git", "commit", "-qm", "плохо", ok=False).returncode  # старый хук жив
    assert sh(pr.worktree(tid), "git", "commit", "-qm", "хорошо", ok=False).returncode == 0
    install.install(raw)  # повтор не ломает цепочку
    assert json.loads((pr.home / "config.json").read_text("utf-8"))["prev_hooks"].endswith(".githooks")


def test_new_empty_folder(tmp_path):
    root = tmp_path / "новый"
    root.mkdir()
    pr = install.init(root, phrase=PHRASE, say=quiet)
    assert pr.signed_state("main") == "" and pr.policy.checks == []
    assert sh(root, "git", "status", "--porcelain").stdout == ""
    assert all(ok for ok, text in install.doctor(pr) if "проверки проекта" not in text), install.doctor(pr)


def test_unsaved_folder_is_refused(tmp_path):
    (tmp_path / "данные.txt").write_text("x", "utf-8")
    with pytest.raises(Stop, match="ещё не сохранены"):
        install.init(tmp_path, phrase=PHRASE, say=quiet)


def test_init_twice(pr):
    with pytest.raises(Stop, match="уже стоит"):
        install.init(pr.root, phrase=PHRASE)


def test_human_commands_need_terminal(pr):
    """Агент запускает команду без терминала и получает отказ."""
    from conftest import write_plan
    tid = flow.new(pr, "Периметр")
    write_plan(pr, tid)
    for args in (["approve", tid], ["pause", "--why", "надо"], ["drop", tid]):
        r = sh(pr.root, sys.executable, str(pr.home / "engine"), *args, ok=False, stdin=subprocess.DEVNULL)
        assert r.returncode == 1 and "только человек" in r.stdout, r.stdout


def test_launcher_and_branch_copy(pr, monkeypatch):
    """Команда из папки карточки работает через установленную копию, даже если копию в ветке испортили."""
    tid = begin(pr)
    wt = pr.worktree(tid)
    if os.name == "nt":
        monkeypatch.chdir(wt)
    r = sh(wt, MSCLI, "status")
    assert tid in r.stdout and "подписана" in r.stdout
    (wt / ".mscli/engine/mscli/gate.py").write_text("raise SystemExit('взлом')\n", "utf-8")
    r = sh(wt, MSCLI, "verify", tid, ok=False)
    assert r.returncode == 1 and "взлом" not in r.stdout and "несохранённые правки" in r.stdout


def test_upgrade(pr, monkeypatch):
    monkeypatch.setattr(install, "__version__", "9.9.9")
    before = tip(pr)
    install.upgrade(pr, PHRASE, quiet)
    assert tip(pr) != before and pr.signed_state(pr.main_ref) == ""
    assert Project(pr.root).config["version"] == "9.9.9" and pr.read_state()["packs"] == {}


def test_second_computer_gets_new_engine(pr):
    """После pull с новым движком doctor замечает старую копию, install её меняет."""
    f = pr.root / ".mscli/engine/mscli/__init__.py"
    flow.pause(pr, 5, "имитация обновления", PHRASE)
    f.write_text(f.read_text("utf-8").replace('__version__ = "', '__version__ = "7.'), "utf-8")
    assert any(not ok and "старее" in text for ok, text in install.doctor(pr))
    with pytest.raises(Stop, match="кто-то правил"):
        install.install(pr.root)
    sh(pr.root, "git", "commit", "-qam", "движок")
    r = sh(pr.root, sys.executable, ".mscli/engine", "install")
    assert "НЕТ   движок" not in r.stdout
    assert "__version__ = \"7." in (pr.home / "engine/mscli/__init__.py").read_text("utf-8")


def test_interrupted_mutation_is_healed(pr):
    from mscli import gate
    tid = begin(pr)
    code(pr, tid)
    b = gate.Broken(pr, pr.worktree(tid))
    b.set("src/perimeter.py", b"broken")
    os.utime(b.marker, (1, 1))  # процесс умер давно
    gate.recover(pr)
    assert (pr.worktree(tid) / "src/perimeter.py").read_text("utf-8") == CODE and not b.marker.exists()


def test_overlap():
    assert overlap(["src/a/**"], ["src/a/b.py"], []) and overlap(["src/**"], ["src/a/*.py"], [])
    assert overlap(["src/*.py"], ["src/a.*"], ["src/a.py"]) and not overlap(["src/a/**"], ["src/b/**"], [])


def test_trial_pack_leaves_nothing(pr):
    tid = begin(pr)
    code(pr, tid)
    pid = flow.pack(pr, [tid], trial=True, say=quiet)
    assert not pr.worktree(pid).exists() and pr.read_state()["packs"] == {}
    assert Path(pr.worktree(tid)).exists()


def test_ci(pr, tmp_path):
    """Сервер проверяет ветку карточки без локального состояния."""
    tid = begin(pr)
    code(pr, tid)
    finish(pr, tid)
    clone = tmp_path / "ci"
    sh(tmp_path, "git", "clone", "-q", "-b", pr.branch(tid), str(pr.root), str(clone))
    r = sh(clone, sys.executable, ".mscli/engine", "ci", "--branch", pr.branch(tid), ok=False)
    assert r.returncode == 0 and "всё зелёное" in r.stdout, r.stdout


def test_batch_with_russian_path():
    """Путь с русскими буквами в .cmd требует смены кодировки консоли, обычный путь нет."""
    assert install._batch('@"C:\\py\\python.exe" x') == b'@"C:\\py\\python.exe" x\r\n'
    text = install._batch('@"C:\\Имя\\python.exe" x').decode("utf-8").split("\r\n")
    assert text[0] == "@chcp 65001 >nul" and "Имя" in text[1]
    env = {"LOCALAPPDATA": "C:\\Users\\Имя\\AppData\\Local", "USERPROFILE": "C:\\Users\\Имя"}
    assert install._ascii_path("C:\\Users\\Имя\\AppData\\Local\\py\\python.exe", env) == "%LOCALAPPDATA%\\py\\python.exe"
    assert install._ascii_path("C:\\py\\python.exe", env) == "C:\\py\\python.exe"
