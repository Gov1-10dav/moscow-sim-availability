import os
from pathlib import Path

# HOME -> папка локального запуска. Из неё читаем ключ приложения
HOME = Path(os.environ['SIM_BI_RUNTIME'])
SECRET_KEY = (HOME / 'secret').read_text(encoding='ascii').strip()
# superset.sqlite хранит настройки приложения, пользователей и дашборды
SQLALCHEMY_DATABASE_URI = f'sqlite:///{HOME / "superset.sqlite"}'
# задаём язык интерфейса и формат чисел на графиках
LANGUAGES = {'ru': {'flag': 'ru', 'name': 'Русский'}, 'en': {'flag': 'us', 'name': 'English'}}
BABEL_DEFAULT_LOCALE = 'ru'
D3_FORMAT = {'decimal': ',', 'thousands': '\N{NO-BREAK SPACE}', 'grouping': [3]}
ENABLE_PROXY_FIX = False
RATELIMIT_ENABLED = False
WTF_CSRF_ENABLED = True
