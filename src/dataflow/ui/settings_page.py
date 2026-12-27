"""Preferências. Cada mudança vale na hora."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from ..io.report import VALUE_POLICIES
from .preferences import Preferences
from .session import AUTO_ANALYZE_ROWS
from .theme import GAP, PADDING
from .widgets import button, combo, label, panel, scrollable

ROW_HEIGHTS = {"compact": 22, "normal": 25, "roomy": 31}


class SettingsPage(QWidget):
    changed = Signal(str)

    def __init__(self, preferences: Preferences) -> None:
        super().__init__()
        self._preferences = preferences
        body = QWidget()
        self._sections = QVBoxLayout(body)
        self._sections.setContentsMargins(0, 0, 0, 0)
        self._sections.setSpacing(GAP)

        self._section("Tabela")
        self._choice(
            "Altura das linhas",
            "row_height",
            {"compact": "Compacta", "normal": "Normal", "roomy": "Confortável"},
            "normal",
        )
        self._flag(
            "Animar os avisos de conclusão",
            "animations",
            True,
            "Também segue a opção de animações do Windows.",
        )

        self._section("Diagnóstico")
        self._flag(
            "Analisar qualidade automaticamente",
            "auto_analyze",
            True,
            f"Vale para bases de até {AUTO_ANALYZE_ROWS:n} registros. Nas maiores, use "
            "Dados > Analisar qualidade.",
        )
        markers = QLineEdit(preferences.text("null_markers"))
        markers.setMaximumWidth(360)
        markers.setPlaceholderText("Nenhum")
        markers.setAccessibleName("Marcadores de ausência")
        markers.editingFinished.connect(lambda: self._save("null_markers", markers.text()))
        self._row("Contar como vazios no diagnóstico", markers)
        self._hint("Separados por vírgula, como NA, N/A, NULL. Os dados não são alterados.")

        self._section("Privacidade")
        self._flag(
            "Lembrar projetos recentes",
            "remember_recent",
            True,
            "Guarda só o caminho dos arquivos de projeto, neste computador.",
        )
        self._choice("Valores em relatórios", "report_policy", VALUE_POLICIES, "mask")
        clear = QHBoxLayout()
        clear.addWidget(button("Limpar projetos recentes", self._clear_recent))
        clear.addStretch()
        self._form.addLayout(clear)
        self._hint(
            "O DataFlow não acessa a internet, exceto o servidor PostgreSQL que você configurar. "
            f"Senhas não são gravadas. Preferências em: {preferences.location}"
        )
        self._sections.addStretch()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scrollable(body))

    def _section(self, text: str) -> None:
        area = panel(QWidget())
        area.setMaximumWidth(760)
        self._form = QVBoxLayout(area)
        self._form.setContentsMargins(16, PADDING, 16, 16)
        self._form.setSpacing(8)
        self._sections.addWidget(area)
        self._form.addWidget(label(text, "heading"))

    def _hint(self, text: str) -> None:
        self._form.addWidget(label(text, "muted", wrap=True))

    def _row(self, text: str, field: QWidget) -> None:
        row = QHBoxLayout()
        caption = label(text)
        caption.setMinimumWidth(230)
        row.addWidget(caption)
        row.addWidget(field)
        row.addStretch()
        self._form.addLayout(row)

    def _flag(self, text: str, name: str, default: bool, hint: str) -> None:
        check = QCheckBox(text)
        check.setChecked(self._preferences.flag(name, default))
        check.toggled.connect(lambda value: self._save(name, value))
        self._form.addWidget(check)
        self._hint(hint)

    def _choice(self, text: str, name: str, items: dict[str, str], default: str) -> None:
        box = combo(items, self._preferences.text(name, default))
        box.setMinimumContentsLength(16)
        box.setAccessibleName(text)
        box.activated.connect(lambda: self._save(name, box.currentData()))
        self._row(text, box)

    def _save(self, name: str, value: object) -> None:
        self._preferences.set(name, value)
        if name == "remember_recent" and not value:
            self._preferences.clear_recent()
        self.changed.emit(name)

    def _clear_recent(self) -> None:
        self._preferences.clear_recent()
        self.changed.emit("recent")
