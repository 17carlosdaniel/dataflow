"""Modelos de tabela e desenho dos indicadores de célula."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
from PySide6.QtCore import (
    QAbstractTableModel,
    QItemSelectionModel,
    QModelIndex,
    QPersistentModelIndex,
    QPointF,
    QRect,
    QSize,
    Qt,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPaintEvent,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QSizePolicy,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QWidget,
)

from ..core.quality import TYPE_LABELS, storage_type
from ..core.values import format_value, is_null, same_value
from . import theme
from .icons import icon
from .session import OpenDataset

Index = QModelIndex | QPersistentModelIndex
FLAGS_ROLE = Qt.ItemDataRole.UserRole + 1
CHANGED, ERROR_FLAG, WARNING_FLAG = 1, 2, 4
_MAX_SHOWN = 300
COPY_LIMIT = 500_000

NULL_TEXT = "nulo"
EMPTY_TEXT = "texto vazio"


def display_text(value: Any) -> str:
    """Texto da célula; vazios ganham rótulo e quebras de linha ficam visíveis."""
    if is_null(value):
        return NULL_TEXT
    text = format_value(value)
    if type(value) is str:
        if not text:
            return EMPTY_TEXT
        if text.isspace():
            return "␣" * min(len(text), 20)
        text = text.replace("\r\n", "⏎").replace("\n", "⏎").replace("\r", "⏎").replace("\t", "⇥")
    return text if len(text) <= _MAX_SHOWN else text[:_MAX_SHOWN] + "…"


def _is_labelled_blank(value: Any) -> bool:
    return is_null(value) or (type(value) is str and (not value or value.isspace()))


class FrameModel(QAbstractTableModel):
    """Mostra um DataFrame sem copiá-lo. ``order`` são as posições visíveis."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.df = pd.DataFrame()
        self.order = np.empty(0, dtype="int64")
        self._columns: list[np.ndarray] = []
        self._muted = QColor(theme.MUTED)
        self._italic = QFont(theme.ui_font())
        self._italic.setItalic(True)

    def set_frame(self, df: pd.DataFrame, order: np.ndarray | None = None) -> None:
        self.beginResetModel()
        self.df = df
        self._columns = [df.iloc[:, i].to_numpy() for i in range(df.shape[1])]
        self.order = np.arange(len(df)) if order is None else order
        self.endResetModel()

    def set_order(self, order: np.ndarray) -> None:
        self.beginResetModel()
        self.order = order
        self.endResetModel()

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.order)

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._columns)

    def value(self, index: Index) -> Any:
        return self._columns[index.column()][self.order[index.row()]]

    def row_id(self, row: int) -> Any:
        return self.df.index[self.order[row]]

    def column_name(self, column: int) -> str:
        return self.df.columns[column]

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        value = self.value(index)
        if role == Qt.ItemDataRole.DisplayRole:
            return display_text(value)
        if role == Qt.ItemDataRole.TextAlignmentRole and isinstance(value, (int, Decimal)):
            if not isinstance(value, bool):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        elif role == Qt.ItemDataRole.ForegroundRole and _is_labelled_blank(value):
            return self._muted
        elif role == Qt.ItemDataRole.FontRole and _is_labelled_blank(value):
            return self._italic
        return None

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if role == Qt.ItemDataRole.DisplayRole:
            if orientation == Qt.Orientation.Horizontal:
                return str(self.df.columns[section])
            return str(section + 1)
        if role == Qt.ItemDataRole.TextAlignmentRole and orientation == Qt.Orientation.Horizontal:
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return None


class SimpleFrameModel(FrameModel):
    """Tabelas de apoio: nulos ficam em branco e a gravidade tem símbolo além da cor."""

    SYMBOLS = {"erro": "▲ erro", "aviso": "△ aviso", "info": "○ info"}
    # Só nestas colunas um texto vazio é um dado; nas demais é ausência de comentário.
    VALUES = {"Valor", "Valor mantido", "Valor original", "Valor proposto"}

    def set_frame(self, df: pd.DataFrame, order: np.ndarray | None = None) -> None:
        self._numeric = [
            len(df) > 0
            and all(isinstance(v, (int, Decimal)) for v in df.iloc[:50, i] if v is not None)
            for i in range(df.shape[1])
        ]
        super().set_frame(df, order)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if (
            role == Qt.ItemDataRole.TextAlignmentRole
            and orientation == Qt.Orientation.Horizontal
            and self._numeric[section]
        ):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return super().headerData(section, orientation, role)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        value = self.value(index)
        if role == Qt.ItemDataRole.DisplayRole:
            if is_null(value) or (
                value == "" and self.column_name(index.column()) not in self.VALUES
            ):
                return ""
            if type(value) is int:
                return (
                    f"{value:n}" if self.column_name(index.column()) != "Registro" else str(value)
                )
            return self.SYMBOLS.get(value) if value in self.SYMBOLS else display_text(value)
        if role == Qt.ItemDataRole.ForegroundRole and isinstance(value, str):
            color = theme.SEVERITY_COLORS.get(value)
            return QColor(color) if color else None
        if role == Qt.ItemDataRole.ToolTipRole:
            text = format_value(value)
            return text if len(text) > 24 else None
        if role == Qt.ItemDataRole.TextAlignmentRole and self._numeric[index.column()]:
            return super().data(index, role)
        return None


class QuotedFrameModel(SimpleFrameModel):
    """Prévia: aspas deixam visíveis os espaços nas pontas; o tipo aparece na dica."""

    quoted = {"Valor original", "Valor proposto"}

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if index.isValid() and self.column_name(index.column()) in self.quoted:
            value = self.value(index)
            if role == Qt.ItemDataRole.DisplayRole:
                return (
                    f"“{display_text(value)}”"
                    if type(value) is str and value
                    else display_text(value)
                )
            if role == Qt.ItemDataRole.ToolTipRole:
                return f"{TYPE_LABELS[storage_type([value])]}: {format_value(value)}"
            if role == Qt.ItemDataRole.ForegroundRole and _is_labelled_blank(value):
                return self._muted
        return super().data(index, role)


class DataModel(FrameModel):
    """Tabela principal: acrescenta tipos, alterações, inconsistências e duplicados."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.item: OpenDataset | None = None
        self._types: list[str] = []
        self._original: list[np.ndarray | None] = []
        self._original_positions = np.empty(0, dtype="int64")

    def set_dataset(self, item: OpenDataset | None, order: np.ndarray | None = None) -> None:
        self.item = item
        if item is None:
            self._types, self._original = [], []
            self.set_frame(pd.DataFrame())
            return
        original = item.dataset.original
        sources = item.dataset.pipeline.source_columns()
        self._original_positions = original.index.get_indexer(item.df.index)
        self._original = [
            original[sources[name]].to_numpy() if name in sources else None
            for name in item.df.columns
        ]
        # O cabeçalho é lido durante a troca do modelo: os tipos precisam vir antes.
        self._types = self._describe_types(item.df)
        self.set_frame(item.df, order)

    def refresh_types(self) -> None:
        if self.item and self.item.df is self.df:
            self._types = self._describe_types(self.df)
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self._types) - 1)

    def _describe_types(self, df: pd.DataFrame) -> list[str]:
        profiles = {c.name: c for c in self.item.quality.columns} if self.item.quality else {}
        types = []
        for name in df.columns:
            profile = profiles.get(name)
            stored = profile.stored if profile else storage_type(df[name].tolist())
            label = TYPE_LABELS[stored]
            if profile and profile.recommended not in (stored, "text", "empty"):
                label += f" · {TYPE_LABELS[profile.recommended]}"
            types.append(label)
        return types

    def original_value(self, index: Index) -> tuple[bool, Any]:
        """(coluna existia na origem, valor importado)."""
        source = self._original[index.column()]
        if source is None:
            return False, None
        return True, source[self._original_positions[self.order[index.row()]]]

    def _issues(self, index: Index, value: Any) -> list[tuple[str, str]]:
        key = (self.row_id(index.row()), self.column_name(index.column()))
        # Uma etapa posterior pode ter corrigido o valor que foi sinalizado.
        return [
            (severity, reason)
            for severity, reason, flagged in self.item.issues.cells.get(key, ())
            if same_value(flagged, value)
        ]

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        if role == FLAGS_ROLE:
            value = self.value(index)
            severities = {severity for severity, _ in self._issues(index, value)}
            existed, before = self.original_value(index)
            return (
                (CHANGED if existed and not same_value(before, value) else 0)
                | (ERROR_FLAG if "erro" in severities else 0)
                | (WARNING_FLAG if "aviso" in severities else 0)
            )
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip(index)
        return super().data(index, role)

    def _tooltip(self, index: Index) -> str | None:
        value = self.value(index)
        lines = [
            f"{severity.capitalize()}: {reason}" for severity, reason in self._issues(index, value)
        ]
        existed, before = self.original_value(index)
        if existed and not same_value(before, value):
            lines.append(f"Alterado. Valor importado: “{display_text(before)}”")
        if type(value) is str and value.isspace():
            lines.append(f"Contém apenas {len(value)} espaços")
        text = format_value(value)
        if not lines and len(text) > 30:
            lines.append(text[:1000])
        return "\n".join(lines) or None

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                return f"{self.df.columns[section]}\n{self._types[section]}"
            if role == Qt.ItemDataRole.ToolTipRole:
                return f"{self.df.columns[section]}\nTipo: {self._types[section]}"
            return super().headerData(section, orientation, role)
        row = self.row_id(section)
        if role == Qt.ItemDataRole.DisplayRole:
            return str(row)
        duplicated = row in self.item.issues.duplicate_rows
        if role == Qt.ItemDataRole.ToolTipRole:
            text = f"Registro {row} da origem"
            return text + "\nLinha idêntica a outra da base" if duplicated else text
        if role == Qt.ItemDataRole.DecorationRole and duplicated:
            return icon("duplicate")
        return None


def _draw_marks(painter: QPainter, rect: QRect, flags: int) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if flags & CHANGED:
        painter.fillRect(rect.left(), rect.top() + 3, 3, rect.height() - 7, QColor(theme.ACCENT))
    if flags & (ERROR_FLAG | WARNING_FLAG):
        right, top = rect.right() - 2, rect.top() + 2
        triangle = QPolygonF(
            [QPointF(right - 7, top), QPointF(right, top), QPointF(right, top + 7)]
        )
        color = QColor(theme.ERROR if flags & ERROR_FLAG else theme.WARNING)
        painter.setPen(QPen(color, 1.2))
        if flags & ERROR_FLAG:
            painter.setBrush(color)
        painter.drawPolygon(triangle)
    painter.restore()


class FlagDelegate(QStyledItemDelegate):
    """Triângulo = inconsistência (cheio: erro; vazado: aviso). Barra à esquerda = alterado."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: Index) -> None:
        flags = index.data(FLAGS_ROLE) or 0
        if flags & (ERROR_FLAG | WARNING_FLAG):
            tint = theme.ERROR_TINT if flags & ERROR_FLAG else theme.WARNING_TINT
            painter.fillRect(option.rect, QColor(tint))
        super().paint(painter, option, index)
        if not flags:
            return
        _draw_marks(painter, option.rect, flags)


class Legend(QWidget):
    """O que significa cada marca da tabela, com o mesmo desenho usado nas células."""

    _ITEMS = (
        (CHANGED, "alterado"),
        (ERROR_FLAG, "erro"),
        (WARNING_FLAG, "aviso"),
        (0, "duplicado"),
    )
    _MARK, _SPACE = 14, 16

    def __init__(self) -> None:
        super().__init__()
        self.setAccessibleName("Legenda: " + ", ".join(text for _, text in self._ITEMS))
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def _widths(self) -> list[int]:
        metrics = self.fontMetrics()
        return [self._MARK + 5 + metrics.horizontalAdvance(text) for _, text in self._ITEMS]

    def sizeHint(self) -> QSize:
        return QSize(sum(self._widths()) + self._SPACE * len(self._ITEMS), 24)

    def paintEvent(self, _: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setPen(QColor(theme.MUTED))
        left = 0
        for (flag, text), width in zip(self._ITEMS, self._widths(), strict=True):
            # A barra de alterado fica no início da célula; aqui, junto do nome.
            shift = self._MARK - 3 if flag == CHANGED else 0
            size = self._MARK + (4 if flag == CHANGED else 0)
            mark = QRect(left + shift, (self.height() - size) // 2, self._MARK, size)
            if flag:
                _draw_marks(painter, mark, flag)
            else:
                icon("duplicate").paint(painter, mark)
            words = QRect(left + self._MARK + 5, 0, width, self.height())
            painter.drawText(words, Qt.AlignmentFlag.AlignVCenter, text)
            left += width + self._SPACE


class DataTable(QTableView):
    """QTableView com cópia em TSV e colunas ajustadas a uma amostra."""

    def __init__(self, parent: QWidget | None = None, main: bool = False) -> None:
        super().__init__(parent)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setCornerButtonEnabled(True)
        header = self.horizontalHeader()
        header.setHighlightSections(False)
        header.setMinimumSectionSize(48)
        header.setResizeContentsPrecision(60)
        self.set_row_height(25)
        vertical = self.verticalHeader()
        vertical.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vertical.setDefaultAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if main:
            header.setSectionsMovable(True)
            header.setFixedHeight(42)
            self.setItemDelegate(FlagDelegate(self))
        else:
            vertical.hide()
            self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            header.setStretchLastSection(True)

    def set_row_height(self, height: int) -> None:
        self.verticalHeader().setMinimumSectionSize(height)
        self.verticalHeader().setDefaultSectionSize(height)

    def widen_to_headers(self, maximum: int = 260) -> None:
        """Os tipos no cabeçalho mudaram: alarga o que ficou cortado, sem encolher nada."""
        header = self.horizontalHeader()
        for column in range(self.model().columnCount()):
            wanted = min(header.sectionSizeHint(column) + 6, maximum)
            if not self.isColumnHidden(column) and self.columnWidth(column) < wanted:
                self.setColumnWidth(column, wanted)

    def fit_columns(self, maximum: int = 320) -> None:
        self.resizeColumnsToContents()
        for column in range(self.model().columnCount()):
            width = min(max(self.columnWidth(column) + 10, 76), maximum)
            self.setColumnWidth(column, width)

    def keyPressEvent(self, event: Any) -> None:
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            event.accept()
        else:
            super().keyPressEvent(event)

    def copy_selection(self, with_header: bool = False) -> str | None:
        """Copia o retângulo selecionado. Devolve um aviso quando não é possível."""
        ranges = self.selectionModel().selection()
        if not ranges:
            return "Nenhuma célula selecionada."
        header = self.horizontalHeader()
        columns = sorted(
            {
                c
                for r in ranges
                for c in range(r.left(), r.right() + 1)
                if not self.isColumnHidden(c)
            },
            key=header.visualIndex,
        )
        rows = sorted({row for r in ranges for row in range(r.top(), r.bottom() + 1)})
        if len(rows) * len(columns) > COPY_LIMIT:
            return f"Seleção grande demais para copiar (limite: {COPY_LIMIT:n} células). Exporte."
        model: FrameModel = self.model()

        def cell(row: int, column: int) -> str:
            index = model.index(row, column)
            if not any(r.contains(index) for r in ranges):
                return ""
            text = format_value(model.value(index))
            if any(c in text for c in '\t\r\n"'):
                text = '"' + text.replace('"', '""') + '"'
            return text

        lines = ["\t".join(cell(row, column) for column in columns) for row in rows]
        if with_header:
            lines.insert(0, "\t".join(model.column_name(c) for c in columns))
        QGuiApplication.clipboard().setText("\n".join(lines))
        return None

    def selected_row_ids(self) -> list[int]:
        model: FrameModel = self.model()
        rows = {
            row for r in self.selectionModel().selection() for row in range(r.top(), r.bottom() + 1)
        }
        return [int(model.row_id(row)) for row in sorted(rows)]

    def selected_columns(self) -> list[str]:
        model: FrameModel = self.model()
        found = {
            c for r in self.selectionModel().selection() for c in range(r.left(), r.right() + 1)
        }
        return [model.column_name(c) for c in sorted(found)]

    def go_to(self, row_id: Any, column: str | None) -> bool:
        """Leva a seleção até um registro da origem. False se um filtro o esconde."""
        model: FrameModel = self.model()
        position = model.df.index.get_indexer([row_id])[0]
        found = np.flatnonzero(model.order == position)
        if position < 0 or not len(found):
            return False
        target = 0
        if column and column in model.df.columns:
            target = model.df.columns.get_loc(column)
            self.setColumnHidden(target, False)
        index = model.index(int(found[0]), target)
        self.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
        self.selectionModel().setCurrentIndex(
            index, QItemSelectionModel.SelectionFlag.ClearAndSelect
        )
        self.setFocus()
        return True


def simple_table(
    model: FrameModel, on_activate: Callable[[QModelIndex], None] | None = None
) -> DataTable:
    table = DataTable()
    table.setModel(model)
    if on_activate:
        table.doubleClicked.connect(on_activate)
        table.activated.connect(on_activate)
    return table


def format_moment(value: dt.datetime) -> str:
    return value.strftime("%d/%m/%Y %H:%M")
