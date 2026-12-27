"""Área principal: bases abertas, pesquisa, filtros e a tabela de dados."""

from __future__ import annotations

from functools import partial

import numpy as np
import pandas as pd
from PySide6.QtCore import QModelIndex, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QMenu,
    QStackedLayout,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from ..core.pipeline import compare_frames
from ..core.selection import OPERATORS, WITHOUT_VALUE, Condition, select_rows
from ..core.values import amount, format_value, is_blank
from .icons import icon
from .session import OpenDataset, Session
from .table import DataModel, DataTable, Legend
from .theme import GAP
from .widgets import button, combo, label, panel, tool_button

# Até este tamanho ordenar e filtrar é imediato; acima, roda em segundo plano.
_INLINE_ROWS = 20_000


class DataPage(QWidget):
    message = Signal(str, str)
    column_selected = Signal(object)
    view_changed = Signal()
    operation_requested = Signal(str, dict)
    close_requested = Signal(object)

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session
        self._conditions: list[Condition] = []
        self._special: str | None = None
        self._sort: tuple[str, bool] | None = None
        self._hidden: dict[int, set[str]] = {}

        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setTabsClosable(True)
        self.tabs.setDrawBase(False)
        self.tabs.setElideMode(Qt.TextElideMode.ElideMiddle)
        self.tabs.currentChanged.connect(self._tab_chosen)
        self.tabs.tabCloseRequested.connect(
            lambda i: self.close_requested.emit(self._session.items[i])
        )

        self.search = QLineEdit()
        self.search.setPlaceholderText("Localizar em todas as colunas")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(90)
        self.search.setMaximumWidth(280)
        self.search.setAccessibleName("Localizar")
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self.refresh_view)
        self.search.textChanged.connect(lambda _: self._timer.start())

        self._column = combo([])
        self._column.setAccessibleName("Coluna do filtro")
        self._operator = combo(OPERATORS)
        self._operator.setAccessibleName("Condição do filtro")
        self._value = QLineEdit()
        self._value.setPlaceholderText("Valor")
        self._value.setAccessibleName("Valor do filtro")
        self._value.setMinimumWidth(60)
        self._column.setMinimumContentsLength(5)
        self._column.setMaximumWidth(240)
        self._value.setMaximumWidth(150)
        self._value.returnPressed.connect(self._add_condition)
        self._operator.currentIndexChanged.connect(
            lambda: self._value.setEnabled(self._operator.currentData() not in WITHOUT_VALUE)
        )
        self._show = combo(
            {
                "": "Todas as linhas",
                "issues": "Com problemas",
                "changed": "Alteradas",
                "duplicates": "Duplicadas",
            }
        )
        self._show.setAccessibleName("Mostrar registros")
        for box in (self._show, self._operator):
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._show.ensurePolished()
        self._show.setMinimumWidth(self._show.sizeHint().width())
        self._show.currentIndexChanged.connect(self._special_chosen)

        # Dois grupos: o que aparece na tabela e, depois de um espaço, a montagem de um filtro.
        controls = QHBoxLayout()
        controls.setSpacing(6)
        controls.addWidget(self.search, 3)
        controls.addWidget(self._show)
        controls.addSpacing(GAP)
        controls.addWidget(self._column, 2)
        controls.addWidget(self._operator)
        controls.addWidget(self._value, 1)
        controls.addWidget(tool_button("filter", "Adicionar filtro", self._add_condition))
        controls.addStretch()
        controls.addWidget(tool_button("columns", "Mostrar ou ocultar colunas", self.columns_menu))

        self._chips = QWidget()
        self._chip_layout = QHBoxLayout(self._chips)
        self._chip_layout.setContentsMargins(0, 0, 0, 0)
        self._chip_layout.setSpacing(6)
        self._chips.hide()

        self.model = DataModel(self)
        self.table = DataTable(main=True)
        self.table.setModel(self.model)
        self.table.setAccessibleName("Tabela de dados")
        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(False)
        header.sectionDoubleClicked.connect(self._toggle_sort)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._header_menu)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._cell_menu)
        self._anchor: tuple[int, str] | None = None
        self.table.selectionModel().currentChanged.connect(self._current_changed)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self.view_changed.emit())

        self._empty = label("Nenhum registro corresponde à pesquisa e aos filtros.", "muted")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._content = QStackedLayout()
        self._content.addWidget(self.table)
        self._content.addWidget(self._empty)

        area = panel(QWidget())
        body = QVBoxLayout(area)
        body.setContentsMargins(8, 8, 8, 8)
        body.setSpacing(8)
        body.addLayout(controls)
        body.addWidget(self._chips)
        body.addLayout(self._content, 1)
        self._legend = Legend()
        top = QHBoxLayout()
        top.addWidget(self.tabs, 1)
        top.addWidget(self._legend)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(top)
        layout.addWidget(area, 1)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        # Em janela estreita o espaço é das bases abertas; as dicas das células explicam as marcas.
        self._legend.setVisible(self.width() >= 2 * self._legend.sizeHint().width())

    # --- bases abertas ---

    def refresh_tabs(self) -> None:
        self.tabs.blockSignals(True)
        while self.tabs.count():
            self.tabs.removeTab(0)
        for item in self._session.items:
            position = self.tabs.addTab(item.dataset.name)
            path = item.dataset.source_path
            self.tabs.setTabToolTip(position, str(path) if path else item.dataset.name)
        if self._session.current:
            self.tabs.setCurrentIndex(self._session.items.index(self._session.current))
        self.tabs.blockSignals(False)

    def _tab_chosen(self, position: int) -> None:
        if position >= 0:
            self._session.select(self._session.items[position])

    def show_dataset(self) -> None:
        """Troca de base: filtros e ordenação são da base anterior e deixam de valer."""
        self._conditions, self._special, self._sort, self._anchor = [], None, None, None
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._show.blockSignals(True)
        self._show.setCurrentIndex(0)
        self._show.blockSignals(False)
        self.refresh_tabs()
        self._reload(fit=True)

    def refresh_data(self) -> None:
        self._reload(fit=False)

    def _reload(self, fit: bool) -> None:
        item = self._session.current
        previous = list(self.model.df.columns)
        names = list(item.df.columns) if item else []
        self._conditions = [c for c in self._conditions if c.column in names]
        if self._sort and self._sort[0] not in names:
            self._sort = None
        self.model.set_dataset(item)
        self._fit_numbers(item)
        current = self._column.currentData()
        self._column.clear()
        for name in names:
            self._column.addItem(name, name)
        self._column.setCurrentIndex(max(self._column.findData(current), 0))
        hidden = self._hidden.setdefault(id(item), set())
        for position, name in enumerate(names):
            self.table.setColumnHidden(position, name in hidden)
        if fit or previous != names:
            self.table.fit_columns(260)
        self._draw_chips()
        self.refresh_view()

    def _fit_numbers(self, item: OpenDataset | None) -> None:
        """Número e ícone de duplicidade lado a lado, sem depender das linhas visíveis."""
        largest = str(max(item.df.index, default=0)) if item else "0"
        numbers = self.table.verticalHeader()
        numbers.setFixedWidth(numbers.fontMetrics().horizontalAdvance(largest) + 44)

    def refresh_quality(self) -> None:
        self.model.refresh_types()
        self.table.widen_to_headers()
        self.table.viewport().update()
        self.table.verticalHeader().viewport().update()
        if self._special in ("issues", "duplicates"):
            self.refresh_view()

    # --- seleção de registros ---

    def _special_rows(self) -> pd.Index | None:
        item = self._session.current
        if self._special == "issues":
            table = item.issues.table
            return pd.Index(table.loc[table["severity"] != "info", "row"].unique())
        if self._special == "duplicates":
            return pd.Index(sorted(item.issues.duplicate_rows))
        if self._special == "changed":
            sources = item.dataset.pipeline.source_columns()
            kept = [name for name in item.df.columns if name in sources]
            before = item.dataset.original[[sources[name] for name in kept]].set_axis(kept, axis=1)
            return pd.Index(compare_frames(before, item.df[kept])["row"].unique())
        return None

    def refresh_view(self) -> None:
        item = self._session.current
        if item is None:
            return
        search, conditions, sort = self.search.text(), tuple(self._conditions), self._sort
        if not (search or conditions or sort or self._special):
            self._show_order(np.arange(len(item.df)))
            return

        def work(context: object = None) -> np.ndarray:
            return select_rows(
                item.df,
                search,
                conditions,
                self._special_rows(),
                sort[0] if sort else None,
                bool(sort and sort[1]),
                context,
            )

        if len(item.df) <= _INLINE_ROWS:
            self._show_order(work())
        elif not self._session.runner.run(
            "Filtrando e ordenando",
            work,
            lambda order: item is self._session.current and self._show_order(order),
        ):
            self._timer.start()

    def _show_order(self, order: np.ndarray) -> None:
        anchor = self._anchor
        scroll = self.table.horizontalScrollBar().value()
        self.model.set_order(order)
        header = self.table.horizontalHeader()
        header.setSortIndicatorShown(self._sort is not None)
        if self._sort:
            column = self.model.df.columns.get_loc(self._sort[0])
            header.setSortIndicator(
                column,
                Qt.SortOrder.DescendingOrder if self._sort[1] else Qt.SortOrder.AscendingOrder,
            )
        self._content.setCurrentIndex(0 if len(order) or self.model.df.empty else 1)
        if len(order):
            self._restore_current(anchor)
            self.table.horizontalScrollBar().setValue(scroll)
        self.view_changed.emit()

    def _restore_current(self, anchor: tuple[int, str] | None) -> None:
        """Volta ao registro em que se estava, quando ele continua visível."""
        row = column = 0
        if anchor:
            position = self.model.df.index.get_indexer([anchor[0]])[0]
            found = np.flatnonzero(self.model.order == position)
            row = int(found[0]) if position >= 0 and len(found) else 0
            if anchor[1] in self.model.df.columns:
                column = self.model.df.columns.get_loc(anchor[1])
        self.table.setCurrentIndex(self.model.index(row, column))

    @property
    def visible_rows(self) -> np.ndarray:
        return self.model.order

    @property
    def current_column(self) -> str | None:
        index = self.table.currentIndex()
        return self.model.column_name(index.column()) if index.isValid() else None

    @property
    def is_filtered(self) -> bool:
        return len(self.model.order) != len(self.model.df)

    def _toggle_sort(self, column: int) -> None:
        name = self.model.column_name(column)
        if self._sort and self._sort[0] == name:
            self._sort = None if self._sort[1] else (name, True)
        else:
            self._sort = (name, False)
        self.refresh_view()

    def sort_by(self, name: str, descending: bool) -> None:
        self._sort = (name, descending)
        self.refresh_view()

    def clear_sort(self) -> None:
        self._sort = None
        self.refresh_view()

    def _special_chosen(self) -> None:
        self._special = self._show.currentData() or None
        self.refresh_view()

    def _add_condition(self) -> None:
        operator, value = self._operator.currentData(), self._value.text()
        if self._session.current is None or not self._column.currentData():
            return
        if operator not in WITHOUT_VALUE and not value:
            self._value.setFocus()
            return
        self.add_condition(Condition(self._column.currentData(), operator, value))
        self._value.clear()

    def add_condition(self, condition: Condition) -> None:
        if condition not in self._conditions:
            self._conditions.append(condition)
        self._draw_chips()
        self.refresh_view()

    def _remove_condition(self, condition: Condition | None) -> None:
        self._conditions = [c for c in self._conditions if condition and c != condition]
        self._draw_chips()
        self.refresh_view()

    def _draw_chips(self) -> None:
        while self._chip_layout.count():
            child = self._chip_layout.takeAt(0).widget()
            if child:
                child.deleteLater()
        for condition in self._conditions:
            chip = button(
                condition.label, partial(self._remove_condition, condition), icon_name="close"
            )
            chip.setToolTip("Remover este filtro")
            self._chip_layout.addWidget(chip)
        if len(self._conditions) > 1:
            self._chip_layout.addWidget(
                button("Limpar filtros", partial(self._remove_condition, None))
            )
        self._chip_layout.addStretch()
        self._chips.setVisible(bool(self._conditions))

    # --- colunas e menus ---

    def _current_changed(self, current: QModelIndex, previous: QModelIndex) -> None:
        if not current.isValid():
            return
        name = self.model.column_name(current.column())
        self._anchor = int(self.model.row_id(current.row())), name
        if not previous.isValid() or previous.column() != current.column():
            self.column_selected.emit(name)

    def set_column_hidden(self, name: str, hidden: bool) -> None:
        names = self._hidden.setdefault(id(self._session.current), set())
        names.add(name) if hidden else names.discard(name)
        self.table.setColumnHidden(self.model.df.columns.get_loc(name), hidden)

    def columns_menu(self) -> None:
        if self._session.current is None:
            return
        menu = QMenu(self)
        hidden = self._hidden.get(id(self._session.current), set())
        menu.addAction(
            "Mostrar todas", lambda: [self.set_column_hidden(name, False) for name in list(hidden)]
        )
        menu.addSeparator()
        visible = len(self.model.df.columns) - len(hidden)
        for name in self.model.df.columns:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name not in hidden)
            action.setEnabled(name in hidden or visible > 1)
            action.toggled.connect(lambda shown, name=name: self.set_column_hidden(name, not shown))
        menu.exec(self.cursor().pos())

    def _header_menu(self, position: QPoint) -> None:
        column = self.table.horizontalHeader().logicalIndexAt(position)
        if column < 0:
            return
        name = self.model.column_name(column)
        menu = QMenu(self)
        menu.addAction("Ordenar crescente", partial(self.sort_by, name, False))
        menu.addAction("Ordenar decrescente", partial(self.sort_by, name, True))
        if self._sort:
            menu.addAction("Voltar à ordem da origem", self.clear_sort)
        menu.addSeparator()
        menu.addAction("Somente vazios", partial(self.add_condition, Condition(name, "blank")))
        menu.addAction(
            "Somente preenchidos", partial(self.add_condition, Condition(name, "filled"))
        )
        menu.addSeparator()
        for key, text in (
            ("rename_column", "Renomear…"),
            ("drop_columns", "Remover coluna…"),
            ("split_column", "Separar coluna…"),
        ):
            menu.addAction(text, partial(self._request, key, name))
        menu.addSeparator()
        hide = menu.addAction("Ocultar", partial(self.set_column_hidden, name, True))
        shown = sum(not self.table.isColumnHidden(i) for i in range(self.model.columnCount()))
        hide.setEnabled(shown > 1)
        menu.exec(self.table.horizontalHeader().mapToGlobal(position))

    def _request(self, operation: str, name: str) -> None:
        key = "columns" if operation == "drop_columns" else "column"
        self.operation_requested.emit(operation, {key: [name] if key == "columns" else name})

    def _cell_menu(self, position: QPoint) -> None:
        index = self.table.indexAt(position)
        if not index.isValid():
            return
        name, value = self.model.column_name(index.column()), self.model.value(index)
        row = int(self.model.row_id(index.row()))
        menu = QMenu(self)
        menu.addAction(icon("copy"), "Copiar", self.copy)
        menu.addAction("Copiar com cabeçalhos", partial(self.copy, True))
        menu.addSeparator()
        condition = (
            Condition(name, "blank")
            if is_blank(value)
            else Condition(name, "equals", format_value(value))
        )
        menu.addAction(
            icon("filter"), "Filtrar por este valor", partial(self.add_condition, condition)
        )
        menu.addSeparator()
        menu.addAction(
            icon("edit"),
            "Corrigir valor…",
            partial(
                self.operation_requested.emit,
                "set_value",
                {"rows": [row], "column": name, "value": format_value(value) or None},
            ),
        )
        selected = self.table.selected_row_ids()
        menu.addAction(
            icon("remove"),
            f"Remover {amount(len(selected), 'registro selecionado', 'registros selecionados')}…",
            partial(self.operation_requested.emit, "remove_rows", {"rows": selected}),
        )
        menu.exec(self.table.viewport().mapToGlobal(position))

    def copy(self, with_header: bool = False) -> None:
        problem = self.table.copy_selection(with_header)
        if problem:
            self.message.emit(problem, "warning")

    def locate(self, row_id: object, column: str | None) -> None:
        if self.table.go_to(row_id, column):
            return
        self._conditions, self._special = [], None
        self.search.clear()
        self._timer.stop()
        self._show.blockSignals(True)
        self._show.setCurrentIndex(0)
        self._show.blockSignals(False)
        self._draw_chips()
        self._show_order(np.arange(len(self.model.df)))
        if self.table.go_to(row_id, column):
            self.message.emit("Os filtros foram limpos para mostrar o registro.", "muted")
        else:
            self.message.emit("O registro não existe mais nesta base.", "warning")
