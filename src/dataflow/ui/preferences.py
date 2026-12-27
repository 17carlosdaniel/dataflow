"""Preferências locais do usuário. Nunca guarda senhas nem dados importados."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QSettings

_RECENT_LIMIT = 8


class Preferences:
    def __init__(self) -> None:
        self._store = QSettings(
            QSettings.Format.IniFormat, QSettings.Scope.UserScope, "DataFlow", "DataFlow"
        )

    @property
    def location(self) -> str:
        return self._store.fileName()

    def flag(self, name: str, default: bool) -> bool:
        return self._store.value(name, default, type=bool)

    def text(self, name: str, default: str = "") -> str:
        return self._store.value(name, default, type=str)

    def set(self, name: str, value: object) -> None:
        self._store.setValue(name, value)

    def raw(self, name: str) -> object:
        return self._store.value(name)

    @property
    def recent(self) -> list[str]:
        if not self.flag("remember_recent", True):
            return []
        value = self._store.value("recent", [])
        return [value] if isinstance(value, str) else list(value or [])

    def add_recent(self, path: str) -> None:
        if self.flag("remember_recent", True):
            items = [path, *(p for p in self.recent if p != path)]
            self.set("recent", items[:_RECENT_LIMIT])

    def clear_recent(self) -> None:
        self._store.remove("recent")

    @property
    def null_markers(self) -> list[str]:
        return [m.strip() for m in self.text("null_markers").split(",") if m.strip()]

    @property
    def animations(self) -> bool:
        """Respeita a opção “Mostrar animações no Windows”."""
        if not self.flag("animations", True):
            return False
        if sys.platform != "win32":
            return True
        enabled = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
        return bool(enabled.value)
