"""Relatório de qualidade, etapas e migração da base atual."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QTabWidget, QVBoxLayout, QWidget

from ..io.report import VALUE_POLICIES, build_report
from .session import Session
from .table import SimpleFrameModel, simple_table
from .theme import GAP, PADDING
from .widgets import button, combo, label, panel, set_primary


class ReportPage(QWidget):
    export_requested = Signal(object)

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session
        self._sheets: dict | None = None
        self._policy = combo(VALUE_POLICIES, session.preferences.text("report_policy", "mask"))
        self._policy.setMinimumContentsLength(20)
        self._policy.setAccessibleName("Valores no relatório")
        self._category = combo({"": "Todas as categorias"})
        self._category.setMinimumContentsLength(18)
        self._category.setAccessibleName("Categoria")
        self._severities = {
            key: QCheckBox(text)
            for key, text in (("erro", "Erros"), ("aviso", "Avisos"), ("info", "Informações"))
        }
        self._generate = button("Gerar relatório", self.generate, primary=True)
        self._export = button("Exportar…", lambda: self.export_requested.emit(self._sheets))
        bar = panel(QWidget())
        controls = QHBoxLayout(bar)
        controls.setContentsMargins(PADDING, 8, PADDING, 8)
        controls.setSpacing(8)
        controls.addWidget(self._policy)
        controls.addWidget(self._category)
        for key, check in self._severities.items():
            check.setChecked(key != "info")
            controls.addWidget(check)
        controls.addStretch()
        controls.addWidget(self._generate)
        controls.addWidget(self._export)
        self._message = label(role="muted", wrap=True)
        self._message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._tabs = QTabWidget()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GAP)
        layout.addWidget(bar)
        layout.addWidget(self._message, 1)
        layout.addWidget(self._tabs, 1)
        self.refresh()

    def refresh(self) -> None:
        item = self._session.current
        self._sheets = None
        self._tabs.hide()
        self._message.show()
        self._export.setEnabled(False)
        self._highlight_next()
        self._generate.setEnabled(item is not None)
        self._message.setText(
            "Importe uma base para gerar relatórios."
            if item is None
            else f"Relatório de “{item.dataset.name}”: resumo, colunas, inconsistências, etapas "
            "aplicadas e resultado da migração.\nValores são mascarados por padrão."
        )
        chosen = self._category.currentData()
        self._category.clear()
        self._category.addItem("Todas as categorias", "")
        if item:
            for name in sorted(item.issues.table["category"].unique()):
                self._category.addItem(name, name)
        self._category.setCurrentIndex(max(self._category.findData(chosen), 0))

    def generate(self) -> None:
        item = self._session.current
        if item is None:
            return
        if item.quality is None:
            self._session.analyze(self.generate)
            return
        policy = self._policy.currentData()
        severities = [key for key, check in self._severities.items() if check.isChecked()]
        category = self._category.currentData()

        def work(_: object) -> dict:
            return build_report(
                item.dataset,
                item.result,
                item.quality,
                policy,
                severities,
                [category] if category else None,
                item.migration,
            )

        self._session.runner.run("Gerando relatório", work, self._show)

    def _show(self, sheets: dict) -> None:
        self._sheets = sheets
        while self._tabs.count():
            self._tabs.widget(0).deleteLater()
            self._tabs.removeTab(0)
        for name, frame in sheets.items():
            model = SimpleFrameModel(self._tabs)
            model.set_frame(frame)
            table = simple_table(model)
            table.fit_columns(340)
            self._tabs.addTab(
                table, f"{name} ({len(frame):n})" if name not in ("Resumo", "Migração") else name
            )
        self._message.hide()
        self._tabs.show()
        self._export.setEnabled(True)
        self._highlight_next()

    def _highlight_next(self) -> None:
        set_primary(self._generate, self._sheets is None)
        set_primary(self._export, self._sheets is not None)
