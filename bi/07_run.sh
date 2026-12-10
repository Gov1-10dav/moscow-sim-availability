#!/bin/sh
# готовим окружение, создаём учебные дашборды и запускаем Superset
set -eu

project=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
runtime=${SIM_BI_RUNTIME:-"$project/.local"}
mkdir -p "$runtime"
runtime=$(CDPATH= cd -- "$runtime" && pwd)
export SIM_BI_RUNTIME="$runtime"
export SUPERSET_CONFIG_PATH="$project/08_superset_config.py"
export FLASK_APP=superset
python=${SIM_BI_PYTHON:-"$runtime/venv/bin/python"}
# если окружение ещё не создано, ставим зависимости из requirements.txt
if [ ! -x "$python" ]; then
    command -v uv >/dev/null || {
        printf '%s\n' 'Install uv or set SIM_BI_PYTHON to a Python environment with the BI requirements.' >&2
        exit 1
    }
    uv venv --python 3.11 "$runtime/venv"
    uv pip install --python "$python" -r "$project/requirements.txt"
fi

# создаём ключ и пароль для локального запуска при первом старте
"$python" - "$runtime" <<'PY'
import secrets
import sys
from pathlib import Path

for filename, size in [('secret', 48), ('password', 18)]:
    path = Path(sys.argv[1]) / filename
    try:
        with path.open('x', encoding='ascii') as handle:
            handle.write(secrets.token_urlsafe(size) + '\n')
        path.chmod(0o600)
    except FileExistsError:
        pass
PY
launcher="$(dirname -- "$python")/superset"
# подготавливаем служебную базу Superset и загружаем настройки дашбордов
"$launcher" db upgrade
"$launcher" init
"$python" "$project/09_seed_dashboards.py"
printf '\n%s\n' 'http://localhost:8089/superset/dashboard/sim-city/'
printf '%s\n' 'http://localhost:8089/superset/dashboard/sim-availability/'
printf '%s\n' 'Login: course' "Password file: $runtime/password"
exec "$launcher" run --host=127.0.0.1 --port=8089 --with-threads
