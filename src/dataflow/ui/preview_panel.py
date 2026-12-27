"""Prévia de uma etapa: o que muda, o que não pôde ser tratado e o resultado completo."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QTabWidget, QVBoxLayout, QWidget

from ..core.pipeline import Preview
from ..core.values import amount
from .session import IssueIndex
from .table import FrameModel, QuotedFrameModel, SimpleFrameModel, simple_table
from .theme import GAP, PADDING
from .widgets import button, label, panel, refit_tabs, set_figures


class PreviewPanel(QWidget):
    applied = Signal(object, object)
    edited = Signal()
    cancelled = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._preview: Preview | None = None
        self._issues: IssueIndex | None = None
        self._title = label(role="heading", wrap=True)
        self._summary = label(wrap=True)
        self._scope = label(role="muted", wrap=True)
        self._apply = button("Aplicar", self._confirm, primary=True)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addWidget(button("Cancelar", self.cancelled.emit))
        actions.addWidget(button("Editar regra", self.edited.emit))
        actions.addWidget(self._apply)

        strip = panel(QWidget())
        texts = QVBoxLayout()
        texts.setSpacing(4)
        texts.addWidget(self._title)
        texts.addWidget(self._summary)
        texts.addWidget(self._scope)
        top = QHBoxLayout(strip)
        top.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        top.setSpacing(2 * PADDING)
        top.addLayout(texts, 1)
        top.addLayout(actions)

        self._changes = QuotedFrameModel(self)
        self._problems = SimpleFrameModel(self)
        self._removed = FrameModel(self)
        self._result = FrameModel(self)
        self._tabs = QTabWidget()
        self._tables = [
            simple_table(m) for m in (self._changes, self._problems, self._removed, self._result)
        ]
        for table, name in zip(
            self._tables,
            ("Alterações", "Inconsistências", "Removidos", "Base resultante"),
            strict=True,
        ):
            self._tabs.addTab(table, name)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GAP)
        layout.addWidget(strip)
        layout.addWidget(self._tabs, 1)

    def show_preview(
        self, preview: Preview, issues: IssueIndex, title: str, before: object
    ) -> None:
        self._preview, self._issues = preview, issues
        changes = preview.changes
        self._title.setText(f"Prévia: {title}")
        parts = [
            f"{amount(len(changes), 'valor alterado', 'valores alterados')} em {amount(preview.changed_rows, 'registro', 'registros')}",
            amount(preview.unchanged_rows, "registro sem mudança", "registros sem mudança"),
            amount(
                preview.issues["row"].nunique(), "registro com problema", "registros com problema"
            ),
        ]
        if len(preview.removed):
            parts.insert(
                1, amount(len(preview.removed), "registro removido", "registros removidos")
            )
        if preview.added_columns:
            parts.append("colunas novas: " + ", ".join(preview.added_columns))
        if preview.removed_columns:
            parts.append("colunas que deixam de existir: " + ", ".join(preview.removed_columns))
        set_figures(self._summary, parts)
        scope = f"Calculada sobre os {len(before):n} registros da base, sem amostragem."
        self._scope.setText(f"{preview.note}. {scope}" if preview.note else scope)

        shown = changes.rename(
            columns={
                "row": "Registro",
                "column": "Coluna",
                "before": "Valor original",
                "after": "Valor proposto",
                "kind": "Situação",
            }
        )
        shown = shown.assign(Regra=title)
        self._changes.set_frame(shown)
        problems = preview.issues.rename(
            columns={
                "row": "Registro",
                "column": "Coluna",
                "category": "Categoria",
                "severity": "Gravidade",
                "reason": "Motivo",
                "value": "Valor mantido",
                "suggestion": "Sugestão",
            }
        )
        self._problems.set_frame(problems)
        removed = before.loc[preview.removed]
        self._removed.set_frame(removed.reset_index(names="Registro da origem"))
        self._result.set_frame(preview.result.df)
        for table in self._tables:
            table.fit_columns()
        counts = (len(changes), len(problems), len(removed), len(preview.result.df))
        for i, (name, count) in enumerate(
            zip(
                ("Alterações", "Inconsistências", "Removidos", "Base resultante"),
                counts,
                strict=True,
            )
        ):
            self._tabs.setTabText(i, f"{name} ({count:n})")
        self._tabs.setTabVisible(2, len(removed) > 0)
        self._tabs.setCurrentIndex(
            0 if len(changes) else 2 if len(removed) else 1 if len(problems) else 3
        )
        refit_tabs(self._tabs)
        self._apply.setFocus()

    def _confirm(self) -> None:
        self.applied.emit(self._preview, self._issues)

    def clear(self) -> None:
        self._preview = self._issues = None
        for model in (self._changes, self._problems, self._removed, self._result):
            model.set_frame(model.df.iloc[:0])
