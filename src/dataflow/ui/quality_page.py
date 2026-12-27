"""Diagnóstico por coluna e grupos de duplicidade."""

from __future__ import annotations

import pandas as pd
from PySide6.QtCore import QModelIndex, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.duplicates import KEEP, NORMALIZATIONS, DuplicateReport, find_duplicates
from ..core.quality import TYPE_LABELS
from ..core.values import amount, object_series
from .session import Session
from .table import SimpleFrameModel, simple_table
from .theme import GAP, PADDING
from .widgets import (
    ColumnPicker,
    button,
    combo,
    form_with_action,
    label,
    panel,
    set_figures,
    set_primary,
)


class QualityPage(QWidget):
    column_opened = Signal(str)
    record_opened = Signal(object)
    operation_requested = Signal(str, dict)
    export_requested = Signal(object, str)

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session
        self._summary = label(wrap=True)
        self._basis = label(role="muted", wrap=True)
        self._analyze = button("Analisar qualidade", session.analyze, primary=True)
        strip = panel(QWidget())
        top = QHBoxLayout(strip)
        top.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        top.setSpacing(2 * PADDING)
        texts = QVBoxLayout()
        texts.setSpacing(4)
        texts.addWidget(self._summary)
        texts.addWidget(self._basis)
        top.addLayout(texts, 1)
        top.addWidget(self._analyze)

        self._columns = SimpleFrameModel(self)
        self._table = simple_table(self._columns, self._open_column)
        self._table.setToolTip("Clique duas vezes para abrir a coluna nos dados")
        self.duplicates = DuplicatesView(session)
        self.duplicates.record_opened.connect(self.record_opened)
        self.duplicates.operation_requested.connect(self.operation_requested)
        self.duplicates.export_requested.connect(self.export_requested)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._table, "Colunas")
        self.tabs.addTab(self.duplicates, "Duplicados")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GAP)
        layout.addWidget(strip)
        layout.addWidget(self.tabs, 1)
        self.refresh()

    def refresh(self) -> None:
        item = self._session.current
        self._analyze.setEnabled(item is not None)
        set_primary(self._analyze, item is None or item.quality is None)
        if item is None or item.quality is None:
            self._columns.set_frame(self._columns.df.iloc[:0])
            self._summary.setText(
                "Nenhuma base aberta." if item is None else "Esta base ainda não foi analisada."
            )
            self._basis.setText(
                "" if item is None else "O diagnóstico lê todos os registros e não altera os dados."
            )
            return
        report = item.quality
        parts = [
            amount(report.rows, "registro", "registros"),
            amount(len(report.columns), "coluna", "colunas"),
            amount(report.blank_cells, "campo vazio", "campos vazios"),
            amount(report.invalid_cells, "valor inválido", "valores inválidos"),
            amount(report.warning_cells, "valor com aviso", "valores com aviso"),
            f"{amount(report.duplicates.group_count, 'grupo de linhas idênticas', 'grupos de linhas idênticas')} "
            f"({amount(report.duplicates.surplus_count, 'excedente', 'excedentes')})",
        ]
        notes = []
        for text, names in (
            ("vazias", report.empty_columns),
            ("constantes", report.constant_columns),
            ("com tipos misturados", report.mixed_columns),
        ):
            if names:
                notes.append(
                    f"Colunas {text}: {', '.join(names[:4])}"
                    + (f" e mais {len(names) - 4}" if len(names) > 4 else "")
                )
        set_figures(self._summary, parts, notes)
        self._basis.setText(
            "Contagens sobre a base completa. O tipo recomendado usa até 2.000 valores distintos "
            "por coluna e não converte nada."
        )
        rows = {
            "Coluna": [c.name for c in report.columns],
            "Tipo atual": [TYPE_LABELS[c.stored] for c in report.columns],
            "Recomendado": [TYPE_LABELS[c.recommended] for c in report.columns],
            "Vazios": [c.blank for c in report.columns],
            "Preenchido": [f"{c.filled_percent:.1f}%".replace(".", ",") for c in report.columns],
            "Distintos": [c.distinct for c in report.columns],
            "Inválidos": [c.invalid for c in report.columns],
            "Avisos": [c.warnings for c in report.columns],
            "Menor valor": [c.minimum for c in report.columns],
            "Maior valor": [c.maximum for c in report.columns],
            "Comprimento": [f"{c.min_length}–{c.max_length}" for c in report.columns],
            "Exemplos com problema": [", ".join(c.examples) for c in report.columns],
        }
        self._columns.set_frame(pd.DataFrame(rows, dtype=object))
        self._table.fit_columns(220)

    def _open_column(self, index: QModelIndex) -> None:
        self.column_opened.emit(self._columns.df.iloc[index.row()]["Coluna"])


class DuplicatesView(QWidget):
    record_opened = Signal(object)
    operation_requested = Signal(str, dict)
    export_requested = Signal(object, str)

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session
        self._found: tuple[list[str], str] | None = None
        self._picker = ColumnPicker([])
        self._normalize = combo(NORMALIZATIONS, "exact")
        self._find = button("Localizar duplicados", self.search, primary=True)
        side = QWidget()
        form = QVBoxLayout(side)
        form.setContentsMargins(0, 0, 0, 0)
        form.addWidget(label("Colunas da chave", "muted"))
        form.addWidget(self._picker, 1)
        form.addWidget(
            label(
                "Sem seleção, compara a linha inteira. Chaves vazias não são agrupadas.",
                "muted",
                wrap=True,
            )
        )
        form.addWidget(label("Comparação", "muted"))
        form.addWidget(self._normalize)

        self._summary = label("Escolha as colunas e localize os grupos.", wrap=True)
        self._model = SimpleFrameModel(self)
        self._table = simple_table(self._model, self._open)
        self._table.setToolTip("Clique duas vezes para abrir o registro nos dados")
        self._keep = combo(KEEP, "first")
        self._keep.setMinimumContentsLength(18)
        self._keep.setAccessibleName("Registro mantido em cada grupo")
        self._actions = [
            self._keep,
            button("Remover excedentes…", self._remove),
            button("Remover seleção…", self._remove_selected),
            button("Marcar revisão…", self._mark),
            button("Exportar…", lambda: self.export_requested.emit(self._model.df, "duplicados")),
        ]
        actions = QHBoxLayout()
        actions.setSpacing(6)
        for widget in self._actions:
            actions.addWidget(widget)
        actions.addStretch()
        right = QWidget()
        body = QVBoxLayout(right)
        body.setContentsMargins(4, 4, 4, 4)
        body.setSpacing(8)
        body.addWidget(self._summary)
        body.addWidget(self._table, 1)
        body.addLayout(actions)
        splitter = QSplitter()
        setup = form_with_action(side, self._find)
        setup.layout().setContentsMargins(4, 4, 4, 4)
        splitter.addWidget(setup)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([230, 800])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)
        self._side = form
        self.reset()

    def reset(self) -> None:
        """Os grupos valem só para os dados em que foram calculados."""
        item = self._session.current
        chosen = self._picker.selected
        picker = ColumnPicker(item.df.columns if item else [], chosen)
        self._side.replaceWidget(self._picker, picker)
        self._picker.deleteLater()
        self._picker = picker
        self._found = None
        self._model.set_frame(self._model.df.iloc[:0])
        self._summary.setText("Escolha as colunas e localize os grupos.")
        self._find.setEnabled(item is not None)
        for widget in self._actions:
            widget.setEnabled(False)

    def search(self) -> None:
        item = self._session.current
        columns, normalize = self._picker.selected, self._normalize.currentData()
        df = item.df

        def work(_: object) -> tuple[DuplicateReport, pd.DataFrame]:
            report = find_duplicates(df, columns, normalize)
            ordered = report.groups.sort_values(kind="stable")
            table = df.loc[ordered.index].copy(deep=False)
            table.insert(
                0, "Registro", object_series(ordered.index, table.index), allow_duplicates=True
            )
            table.insert(0, "Grupo", object_series(ordered, table.index), allow_duplicates=True)
            return report, table

        def done(found: tuple[DuplicateReport, pd.DataFrame]) -> None:
            report, table = found
            self._found = (columns, normalize)
            self._model.set_frame(table)
            self._table.fit_columns(220)
            basis = ", ".join(columns) if columns else "linha inteira"
            text = (
                f"Por {basis}: {amount(report.group_count, 'grupo', 'grupos')}, {amount(report.record_count, 'registro', 'registros')} "
                f"envolvidos, {amount(report.surplus_count, 'excedente', 'excedentes')}."
            )
            if report.blank_key_count:
                text += f" {amount(report.blank_key_count, 'registro com chave vazia ficou de fora', 'registros com chave vazia ficaram de fora')}."
            self._summary.setText(text)
            for widget in self._actions:
                widget.setEnabled(report.group_count > 0)

        self._session.runner.run("Procurando duplicados", work, done)

    def _open(self, index: QModelIndex) -> None:
        self.record_opened.emit(self._model.row_id(index.row()))

    def _params(self) -> dict:
        columns, normalize = self._found
        return {"columns": columns, "normalize": normalize}

    def _remove(self) -> None:
        self.operation_requested.emit(
            "remove_duplicates", self._params() | {"keep": self._keep.currentData()}
        )

    def _mark(self) -> None:
        self.operation_requested.emit("mark_duplicates", self._params())

    def _remove_selected(self) -> None:
        rows = self._table.selected_row_ids()
        if rows:
            self.operation_requested.emit("remove_rows", {"rows": rows})
        else:
            self._summary.setText("Selecione na lista os registros que serão removidos.")
