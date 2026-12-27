"""Вход в MSCLI. Копия из папки проекта сразу передаёт работу копии внутри .git:
её агент правкой своей ветки не изменит."""

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def installed():
    if HERE.parent.name != ".mscli" or sys.argv[1:2] in (["install"], ["ci"]):
        return None  # install берёт движок из проекта: так обновление доходит до второго компьютера
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_CONFIG_GLOBAL"}
    p = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=str(HERE), stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, env=env)
    home = (HERE / p.stdout.decode("utf-8", "replace").strip()).resolve() / "mscli"
    if p.returncode or not (home / "engine" / "__main__.py").exists():
        return None
    try:
        python = json.loads((home / "config.json").read_text("utf-8")).get("python", "")
    except (OSError, ValueError):
        python = ""
    return [python if python and Path(python).exists() else sys.executable, str(home / "engine")]


target = installed()
if target:
    sys.exit(subprocess.run([*target, *sys.argv[1:]]).returncode)

from mscli.cli import main  # noqa: E402

sys.exit(main())
