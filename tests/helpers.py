"""Загрузка плагина так же, как это делает Hermes, и поддельный контекст плагина.

Каталог плагина назван с дефисом (`hermes-sdlc`), поэтому обычным `import` его не взять.
Ядро Hermes грузит его как пакет `hermes_plugins.<slug>` (`hermes_cli/plugins_loader.py:436`),
и относительные импорты между модулями работают только при такой загрузке. Тесты повторяют
этот путь, чтобы проверять ровно тот код, который попадёт в Hermes.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO / "plugin" / "hermes-sdlc"
PKG = "hermes_sdlc_under_test"


def _load_from(plugin_dir: Path, pkg: str):
    if pkg in sys.modules:
        return sys.modules[pkg]
    spec = importlib.util.spec_from_file_location(
        pkg, plugin_dir / "__init__.py", submodule_search_locations=[str(plugin_dir)])
    module = importlib.util.module_from_spec(spec)
    module.__package__ = pkg
    sys.modules[pkg] = module
    spec.loader.exec_module(module)
    return module


def load():
    return _load_from(PLUGIN_DIR, PKG)


def sub(name: str):
    load()
    return importlib.import_module(f"{PKG}.{name}")


RISK_PLUGIN_DIR = REPO / "plugin" / "hermes-sdlc-risk"
RISK_PKG = "hermes_sdlc_risk_under_test"


def load_risk():
    return _load_from(RISK_PLUGIN_DIR, RISK_PKG)


def sub_risk(name: str):
    load_risk()
    return importlib.import_module(f"{RISK_PKG}.{name}")


class FakeCtx:
    """Минимальный контекст плагина: только то, чем плагин действительно пользуется."""

    def __init__(self, settings: dict | None = None) -> None:
        self.settings = dict(settings or {})
        self.hooks: dict = {}

    def get_config(self, key: str, default=None):
        return self.settings.get(key, default)

    def register_hook(self, name: str, callback) -> None:
        self.hooks[name] = callback


DESIGN_OK = """# План

## Функциональность

Заметки с необязательной категорией: добавить, показать список, фильтр по категории, сводка.

## Требования

- Формат хранения совместим со старым файлом.
- Исходные тесты не меняются.

## Архитектура

Хранилище одно, чтение и запись идут через него; фильтрация в памяти, без индексов.

Файлы:
- `src/store.py`
- src/cli.py  (новый модуль разбора аргументов)
- tests/test_store.py

## Вопросы и допущения

- Категория сравнивается точно, без учёта регистра: уточнить у человека.
"""

DESIGN_NO_FILES = """## Функциональность

Список заметок.

## Требования

Старый формат читается.

## Архитектура

Сервер принимает задачи и складывает в очередь.

## Вопросы и допущения

Нет.
"""
