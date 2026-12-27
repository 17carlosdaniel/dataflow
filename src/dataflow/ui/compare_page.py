"""Comparação entre duas bases abertas."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

import pandas as pd
from PySide6.QtCore import QModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QSplitter,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from ..core.compare import (
    CHANGED,
    STATUSES,
    CompareOptions,
    Comparison,
    compare,
    suggest_mapping,
)
from ..core.values import amount, is_null
from . import theme
from .session import OpenDataset, Session
from .table import SimpleFrameModel, display_text, simple_table
from .theme import PADDING
from .widgets import (
    button,
    check_item,
    combo,
    form_with_action,
    label,
    mapping_table,
    panel,
    set_figures,
    set_role,
    text_item,
)


class ComparePage(QWidget):
    export_requested = Signal(object)
    import_requested = Signal()

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session
        self._result: Comparison | None = None
        self._frames: tuple[pd.DataFrame, pd.DataFrame] | None = None

        self._base_a = combo([])
        self._base_a.setAccessibleName("Base A, dados anteriores")
        self._base_b = combo([])
        self._base_b.setAccessibleName("Base B, dados atualizados")
        self._base_a.activated.connect(self._rebuild_mapping)
        self._base_b.activated.connect(self._rebuild_mapping)
        self._mapping = mapping_table(["Usar", "Chave", "Base A", "Base B", "Situação"])
        header = self._mapping.horizontalHeader()
        for column in (0, 1, 2, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setMaximumSectionSize(220)
        self._mapping.setMinimumHeight(170)
        self._case = QCheckBox("Ignorar maiúsculas")
        self._spaces = QCheckBox("Ignorar espaços extras")
        self._dates = QCheckBox("Normalizar datas antes de comparar (dia/mês/ano)")
        self._tolerance = QLineEdit("0")
        self._tolerance.setMaximumWidth(90)
        self._tolerance.setAccessibleName("Tolerância numérica")
        self._message = label(role="muted", wrap=True)
        self._run = button("Comparar", self.run, primary=True)

        side = QWidget()
        form = QVBoxLayout(side)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(6)
        form.addWidget(label("Base A: dados anteriores", "muted"))
        form.addWidget(self._base_a)
        form.addWidget(label("Base B: dados atualizados", "muted"))
        form.addWidget(self._base_b)
        form.addWidget(label("Marque a chave e confirme os pares sugeridos", "muted", wrap=True))
        form.addWidget(self._mapping, 1)
        form.addWidget(self._case)
        form.addWidget(self._spaces)
        form.addWidget(self._dates)
        tolerance = QHBoxLayout()
        tolerance.addWidget(label("Tolerância numérica"))
        tolerance.addWidget(self._tolerance)
        tolerance.addStretch()
        form.addLayout(tolerance)

        self._status = combo({"": "Todas as situações"})
        self._status.setMinimumContentsLength(22)
        self._status.setAccessibleName("Situação dos registros")
        self._status.currentIndexChanged.connect(self._filter)
        self._summary = label(wrap=True)
        self._export = button(
            "Exportar relatório…", lambda: self.export_requested.emit(self._result)
        )
        self._records = SimpleFrameModel(self)
        self._records_table = simple_table(self._records)
        self._records_table.selectionModel().currentRowChanged.connect(self._show_record)
        self._detail_title = label(role="heading", wrap=True)
        self._only_differences = QCheckBox("Somente diferenças")
        self._only_differences.setChecked(True)
        self._only_differences.toggled.connect(lambda _: self._show_record())
        self._detail = mapping_table(["Campo", "Anterior (A)", "Atual (B)"])
        self._detail.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        results = QWidget()
        records = panel(QWidget())
        body = QVBoxLayout(records)
        body.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        body.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(self._status)
        top.addStretch()
        top.addWidget(self._export)
        body.addWidget(self._summary)
        body.addLayout(top)
        body.addWidget(self._records_table, 1)
        detail = panel(QWidget())
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        detail_layout.setSpacing(8)
        detail_top = QHBoxLayout()
        detail_top.addWidget(self._detail_title, 1)
        detail_top.addWidget(self._only_differences)
        detail_layout.addLayout(detail_top)
        detail_layout.addWidget(self._detail)
        vertical = QSplitter(Qt.Orientation.Vertical)
        vertical.addWidget(records)
        vertical.addWidget(detail)
        vertical.setSizes([420, 240])
        outer = QVBoxLayout(results)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(vertical)

        empty = panel(QWidget())
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch()
        self._empty_text = label("", "muted", wrap=True)
        self._empty_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self._empty_text)
        self._import = button("Importar dados…", self.import_requested.emit)
        empty_layout.addWidget(self._import, 0, Qt.AlignmentFlag.AlignCenter)
        empty_layout.addStretch()
        holder = QWidget()
        self._stack = QStackedLayout(holder)
        self._stack.addWidget(empty)
        self._stack.addWidget(results)

        setup = panel(form_with_action(side, self._message, self._run))
        setup.layout().setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        splitter = QSplitter()
        splitter.addWidget(setup)
        splitter.addWidget(holder)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([460, 730])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)
        self.refresh()

    # --- configuração ---

    def refresh(self) -> None:
        """Bases abertas ou seus dados mudaram: o resultado anterior deixa de valer."""
        items = self._session.items
        chosen = self._base_a.currentData(), self._base_b.currentData()
        for box, previous, default in ((self._base_a, chosen[0], 0), (self._base_b, chosen[1], 1)):
            box.clear()
            for item in items:
                box.addItem(f"{item.dataset.name} ({len(item.df):n})", item)
            position = items.index(previous) if previous in items else min(default, len(items) - 1)
            box.setCurrentIndex(position)
        self._rebuild_mapping()

    def _bases(self) -> tuple[OpenDataset | None, OpenDataset | None]:
        return self._base_a.currentData(), self._base_b.currentData()

    def _rebuild_mapping(self) -> None:
        self._result = None
        self._stack.setCurrentIndex(0)
        a, b = self._bases()
        ready = a is not None and b is not None and a is not b
        self._run.setEnabled(ready)
        self._import.setVisible(len(self._session.items) < 2)
        if len(self._session.items) < 2:
            self._empty_text.setText("A comparação precisa de duas bases abertas.")
        elif not ready:
            self._empty_text.setText("Escolha bases diferentes em A e B.")
        else:
            self._empty_text.setText("Marque a coluna de chave e clique em Comparar.")
        self._mapping.setRowCount(0)
        self._set_message("")
        if not ready:
            return
        targets = list(b.df.columns)
        matches = suggest_mapping(list(a.df.columns), targets)
        self._mapping.setRowCount(len(matches))
        key = self._guess_key(a)
        for row, match in enumerate(matches):
            is_key = match.source == key and match.exact
            self._mapping.setItem(
                row, 0, check_item(match.exact and not is_key, "Comparar este campo")
            )
            self._mapping.setItem(row, 1, check_item(is_key, "Usar como chave"))
            self._mapping.setItem(row, 2, text_item(match.source))
            box = combo({"": "—"} | {name: name for name in targets}, match.target or "")
            box.setAccessibleName(f"Coluna de B para {match.source}")
            box.activated.connect(lambda _, row=row: self._pair_confirmed(row))
            self._mapping.setCellWidget(row, 3, box)
            self._mapping.setItem(
                row,
                4,
                text_item("Igual" if match.exact else "△ Revisar" if match.target else "Sem par"),
            )

    @staticmethod
    def _guess_key(item: OpenDataset) -> str | None:
        """Pré-marca a primeira coluna única e preenchida que o diagnóstico viu como código."""
        if not item.quality:
            return None
        return next(
            (
                c.name
                for c in item.quality.columns
                if c.recommended in ("identifier", "cpf", "cnpj", "email", "integer")
                and not c.blank
                and c.distinct >= 0.9 * c.total
            ),
            None,
        )

    def _pair_confirmed(self, row: int) -> None:
        chosen = bool(self._mapping.cellWidget(row, 3).currentData())
        self._mapping.item(row, 4).setText("Confirmado" if chosen else "Sem par")
        if self._mapping.item(row, 1).checkState() != Qt.CheckState.Checked:
            self._mapping.item(row, 0).setCheckState(
                Qt.CheckState.Checked if chosen else Qt.CheckState.Unchecked
            )

    def _set_message(self, text: str, role: str = "error") -> None:
        self._message.setText(text)
        set_role(self._message, role)

    def run(self) -> None:
        a, b = self._bases()
        keys, columns = [], []
        for row in range(self._mapping.rowCount()):
            pair = (
                self._mapping.item(row, 2).text(),
                self._mapping.cellWidget(row, 3).currentData(),
            )
            is_key = self._mapping.item(row, 1).checkState() == Qt.CheckState.Checked
            used = self._mapping.item(row, 0).checkState() == Qt.CheckState.Checked
            if (is_key or used) and not pair[1]:
                self._set_message(f"“{pair[0]}” está marcada, mas não tem par na base B.")
                return
            if is_key:
                keys.append(pair)
            elif used:
                columns.append(pair)
        if not keys:
            self._set_message("Marque ao menos uma coluna em “Chave”.")
            return
        if not columns:
            self._set_message("Marque ao menos uma coluna em “Usar”.")
            return
        try:
            tolerance = Decimal(self._tolerance.text().strip().replace(",", ".") or "0")
            if not tolerance.is_finite() or tolerance < 0:
                raise InvalidOperation
        except InvalidOperation:
            self._set_message("A tolerância deve ser um número positivo, como 0,01.")
            return
        self._set_message("")
        options = CompareOptions(
            self._case.isChecked(),
            self._spaces.isChecked(),
            self._dates.isChecked(),
            "dmy",
            tolerance,
        )
        frames = a.df, b.df

        def done(result: Comparison) -> None:
            self._result, self._frames = result, frames
            self._show_result()

        self._session.runner.run(
            "Comparando bases",
            lambda ctx: compare(*frames, keys, columns, options, ctx),
            done,
            self._set_message,
        )

    # --- resultado ---

    def _show_result(self) -> None:
        result = self._result
        self._status.blockSignals(True)
        self._status.clear()
        self._status.addItem(f"Todas as situações ({len(result.records):n})", "")
        for status in STATUSES:
            if result.counts[status]:
                self._status.addItem(f"{status} ({result.counts[status]:n})", status)
        self._status.setCurrentIndex(max(self._status.findData(CHANGED), 0))
        self._status.blockSignals(False)
        set_figures(
            self._summary,
            [
                f"A: {amount(result.rows_a, 'registro', 'registros')}",
                f"B: {amount(result.rows_b, 'registro', 'registros')}",
                *(f"{status}: {count:n}" for status, count in result.counts.items() if count),
            ],
            ["Ausente em B não significa que o registro deva ser excluído de A."],
        )
        self._stack.setCurrentIndex(1)
        self._filter()
        self._records_table.fit_columns(260)

    def _filter(self) -> None:
        if not self._result:
            return
        records = self._result.records
        status = self._status.currentData()
        if status:
            records = records[records["status"] == status]
        self._records.set_frame(
            records.rename(
                columns={
                    "key": "Chave",
                    "status": "Situação",
                    "row_a": "Registro A",
                    "row_b": "Registro B",
                    "reason": "Observação",
                }
            )
        )
        if len(records):
            self._records_table.selectRow(0)
        self._show_record()

    def _show_record(self, current: QModelIndex | None = None, _: object = None) -> None:
        self._detail.setRowCount(0)
        index = current if current is not None else self._records_table.currentIndex()
        if not self._result or not index.isValid():
            self._detail_title.setText("Selecione um registro para ver os campos lado a lado.")
            return
        record = self._records.df.iloc[index.row()]
        row_a, row_b = record["Registro A"], record["Registro B"]
        self._detail_title.setText(f"Chave {record['Chave'] or '(vazia)'}: {record['Situação']}")
        both = not is_null(row_a) and not is_null(row_b)
        found = self._result.differences
        different = (
            set(found.loc[(found["row_a"] == row_a) & (found["row_b"] == row_b), "column_a"])
            if both
            else set()
        )
        frame_a, frame_b = self._frames
        for name_a, name_b in self._result.keys + self._result.columns:
            if both and self._only_differences.isChecked() and name_a not in different:
                continue
            row = self._detail.rowCount()
            self._detail.insertRow(row)
            field = name_a if name_a == name_b else f"{name_a} / {name_b}"
            cells = [
                text_item(("≠ " if name_a in different else "") + field),
                text_item("—" if is_null(row_a) else display_text(frame_a.at[row_a, name_a])),
                text_item("—" if is_null(row_b) else display_text(frame_b.at[row_b, name_b])),
            ]
            for column, cell in enumerate(cells):
                if name_a in different:
                    cell.setForeground(QColor(theme.WARNING if column < 2 else theme.ACCENT))
                self._detail.setItem(row, column, cell)
        if both and not self._detail.rowCount():
            self._detail_title.setText(
                self._detail_title.text() + ". Nenhum campo diferente com as opções escolhidas."
            )
