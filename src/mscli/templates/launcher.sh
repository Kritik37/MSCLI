#!/bin/sh
# Запуск MSCLI из папки проекта: ./mscli status
DIR=$(cd "$(dirname "$0")" && pwd)
for PY in python3 python; do
  if command -v "$PY" >/dev/null 2>&1 && "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    exec "$PY" "$DIR/.mscli/engine" "$@"
  fi
done
command -v py >/dev/null 2>&1 && exec py -3 "$DIR/.mscli/engine" "$@"
echo "MSCLI: нужен Python 3.10 или новее" >&2
exit 1
