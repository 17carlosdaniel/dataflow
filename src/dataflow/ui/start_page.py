"""Estado vazio: abrir arquivo, projeto ou banco."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)

from .preferences import Preferences
from .widgets import button, label, scrollable


class StartPage(QWidget):
    open_file = Signal()
    open_project = Signal()
    open_database = Signal()
    recent_chosen = Signal(str)

    def __init__(self, preferences: Preferences) -> None:
        super().__init__()
        self._preferences = preferences
        self._drop = QFrame()
        self._drop.setObjectName("dropArea")
        self._drop.setMaximumWidth(620)
        area = QVBoxLayout(self._drop)
        area.setContentsMargins(28, 24, 28, 24)
        area.setSpacing(8)
        area.addWidget(label("Importe seus dados para começar", "title", wrap=True))
        area.addWidget(
            label(
                "Escolha de onde vêm os dados ou arraste os arquivos para esta janela.",
                wrap=True,
            )
        )
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.first_action = button(
            "Abrir arquivo", self.open_file.emit, primary=True, icon_name="import"
        )
        actions.addWidget(self.first_action)
        actions.addWidget(button("Abrir projeto", self.open_project.emit, icon_name="folder"))
        actions.addWidget(
            button("Conectar ao banco", self.open_database.emit, icon_name="database")
        )
        actions.addStretch()
        area.addSpacing(6)
        area.addLayout(actions)
        area.addSpacing(6)
        area.addWidget(
            label(
                "Formatos: CSV, TXT, TSV, XLSX, XLSM (sem executar macros), JSON, JSON Lines, SQLite e "
                "PostgreSQL. Os arquivos de origem nunca são alterados.",
                "muted",
                wrap=True,
            )
        )

        self._recent_title = label("Projetos recentes", "heading")
        self._recent = QWidget()
        self._recent.setMaximumWidth(620)
        self._recent_list = QVBoxLayout(self._recent)
        self._recent_list.setContentsMargins(0, 0, 0, 0)
        self._recent_list.setSpacing(2)
        body = QWidget()
        column = QVBoxLayout(body)
        column.setContentsMargins(24, 24, 24, 24)
        column.setSpacing(12)
        column.addStretch(2)
        for widget in (self._drop, self._recent_title, self._recent):
            line = QHBoxLayout()
            line.addStretch(1)
            line.addWidget(widget, 100)
            line.addStretch(1)
            column.addLayout(line)
        self._recent_title.setMaximumWidth(620)
        column.addStretch(3)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scrollable(body))
        self.refresh()

    def refresh(self) -> None:
        while self._recent_list.count():
            self._recent_list.takeAt(0).widget().deleteLater()
        for name in self._preferences.recent:
            path = Path(name)
            link = button(f"{path.stem}   {path.parent}", partial(self.recent_chosen.emit, name))
            link.setObjectName("link")
            link.setToolTip(name)
            self._recent_list.addWidget(link)
        shown = self._recent_list.count() > 0
        self._recent.setVisible(shown)
        self._recent_title.setVisible(shown)

    def set_drop_active(self, active: bool) -> None:
        self._drop.setProperty("active", "true" if active else "false")
        self._drop.style().unpolish(self._drop)
        self._drop.style().polish(self._drop)
