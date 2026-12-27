"""Запуск без установки: py C:\\Tools\\MSCLI init"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from mscli.cli import main  # noqa: E402

sys.exit(main())
