"""Formulário das operações, montado a partir da descrição dos parâmetros."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from ..core.operations import OPERATIONS, Operation, OperationError, Param
from ..core.pipeline import Step, make_step
from ..core.values import amount
from .session import Session
from .theme import PADDING
from .widgets import ColumnPicker, Combo, Spin, button, combo, label, panel, scrollable


class ParamForm(QWidget):
    def __init__(
        self, operation: Operation, columns: list[str], values: dict[str, Any], selected: list[str]
    ) -> None:
        super().__init__()
        self.operation = operation
        self._readers: dict[str, Callable[[], Any]] = {}
        self._rows: dict[str, list[QWidget]] = {}
        layout = QFormLayout(self)
        layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setVerticalSpacing(7)
        for param in operation.params:
            value = values.get(param.name, param.default)
            field = self._build(param, value, columns, selected)
            widgets = [field]
            if param.kind == "bool":
                layout.addRow(field)
            else:
                caption = label(param.label + (" (opcional)" if param.optional else ""), "muted")
                caption.setBuddy(field)
                field.setAccessibleName(param.label)
                layout.addRow(caption, field)
                widgets.append(caption)
            if param.help:
                hint = label(param.help, "muted", wrap=True)
                layout.addRow(hint)
                widgets.append(hint)
            self._rows[param.name] = widgets
        self._update_visibility()

    def _build(self, param: Param, value: Any, columns: list[str], selected: list[str]) -> QWidget:
        name = param.name
        if param.kind == "columns":
            wanted = value if value else ([] if param.optional else selected)
            picker = ColumnPicker(columns, wanted)
            self._readers[name] = lambda: picker.selected
            return picker
        if param.kind in ("column", "choice"):
            box = combo(columns if param.kind == "column" else param.choices)
            initial = value or (selected[0] if param.kind == "column" and selected else None)
            if initial is not None:
                box.setCurrentIndex(max(box.findData(initial), 0))
            box.currentIndexChanged.connect(self._update_visibility)
            self._readers[name] = box.currentData
            return box
        if param.kind == "bool":
            check = QCheckBox(param.label)
            check.setChecked(bool(value))
            self._readers[name] = check.isChecked
            return check
        if param.kind == "int":
            spin = Spin()
            spin.setRange(-1 if param.optional else 0, 100_000)
            if param.optional:
                spin.setSpecialValueText("Não definido")
            spin.setValue(-1 if value is None else value)
            self._readers[name] = lambda: None if spin.value() < 0 else spin.value()
            return spin
        if param.kind == "rows":
            rows = list(value or [])
            shown = ", ".join(map(str, rows[:12])) + ("…" if len(rows) > 12 else "")
            self._readers[name] = lambda: rows
            return label(f"{amount(len(rows), 'selecionado', 'selecionados')}: {shown}", wrap=True)
        edit = QLineEdit("" if value is None else str(value))
        if param.kind == "value":
            self._readers[name] = lambda: edit.text() or None
        else:
            self._readers[name] = edit.text
        return edit

    def _update_visibility(self) -> None:
        for param in self.operation.params:
            if param.show_if and param.show_if[0] in self._readers and param.name in self._rows:
                visible = self._readers[param.show_if[0]]() in param.show_if[1]
                for widget in self._rows[param.name]:
                    widget.setVisible(visible)

    def values(self) -> dict[str, Any]:
        return {name: read() for name, read in self._readers.items()}


class OperationPanel(QWidget):
    """Escolhe a operação, preenche os parâmetros e pede a prévia."""

    preview_requested = Signal(object, object)  # etapa, uid da etapa substituída ou None

    def __init__(self, session: Session) -> None:
        super().__init__()
        panel(self)
        self._session = session
        self._form: ParamForm | None = None
        self._editing: Step | None = None
        self._selected: Callable[[], list[str]] = list
        self._values: dict[str, Any] = {}

        self._heading = label("Nova etapa", "heading")
        self._choice = Combo()
        self._choice.setAccessibleName("Operação")
        self._choice.setMaxVisibleItems(24)
        self._choice.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        category = None
        for operation in OPERATIONS.values():
            if not operation.portable:
                continue
            if operation.category != category:
                category = operation.category
                self._choice.addItem(category.upper())
                item = self._choice.model().item(self._choice.count() - 1)
                item.setFlags(Qt.ItemFlag.NoItemFlags)
            self._choice.addItem(f"  {operation.label}", operation.key)
        self._choice.currentIndexChanged.connect(self._operation_chosen)
        self._body = QVBoxLayout()
        self._error = label(role="error", wrap=True)
        self._error.hide()
        self._preview = button("Ver prévia", self._request, primary=True)
        self._cancel = button("Cancelar edição", self.reset)
        actions = QHBoxLayout()
        actions.addWidget(self._preview, 1)
        actions.addWidget(self._cancel)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        layout.setSpacing(8)
        layout.addWidget(self._heading)
        layout.addWidget(self._choice)
        layout.addLayout(self._body, 1)
        layout.addWidget(self._error)
        layout.addLayout(actions)
        self._operation = "trim"
        self.reset()

    def set_selection_source(self, source: Callable[[], list[str]]) -> None:
        self._selected = source

    def reset(self) -> None:
        self._editing = None
        self._values = {}
        self._heading.setText("Nova etapa")
        self._cancel.hide()
        if not OPERATIONS[self._operation].portable:
            self._operation = "trim"
        self._show_choice()
        self.rebuild()

    def start(self, operation: str, **values: Any) -> None:
        """Abre uma operação já com parâmetros sugeridos."""
        self._editing = None
        self._operation, self._values = operation, values
        self._heading.setText("Nova etapa")
        self._cancel.setText("Cancelar")
        self._cancel.setVisible(not OPERATIONS[operation].portable)
        self._show_choice()
        self.rebuild()

    def edit(self, step: Step, number: int) -> None:
        self._editing = step
        self._operation, self._values = step.operation, dict(step.params)
        self._heading.setText(f"Editando a etapa {number}")
        self._cancel.setText("Cancelar edição")
        self._cancel.show()
        self._show_choice()
        self.rebuild()

    def _show_choice(self) -> None:
        portable = OPERATIONS[self._operation].portable
        self._choice.setVisible(portable)
        if portable:
            self._choice.blockSignals(True)
            self._choice.setCurrentIndex(self._choice.findData(self._operation))
            self._choice.blockSignals(False)
        else:
            self._heading.setText(OPERATIONS[self._operation].label)

    def _operation_chosen(self) -> None:
        self._operation = self._choice.currentData()
        self._values = {}
        self.rebuild()

    def rebuild(self) -> None:
        """Remonta o formulário com as colunas que existem no ponto da etapa."""
        while self._body.count():
            old = self._body.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        self._error.hide()
        item = self._session.current
        self._preview.setEnabled(item is not None)
        if item is None:
            self._form = None
            message = label("Importe uma base para criar etapas.", "muted", wrap=True)
            message.setAlignment(Qt.AlignmentFlag.AlignTop)
            self._body.addWidget(message)
            return
        columns = item.dataset.pipeline.columns_before(self._editing.uid if self._editing else None)
        selected = [c for c in self._selected() if c in columns]
        self._form = ParamForm(OPERATIONS[self._operation], columns, self._values, selected)
        self._body.addWidget(scrollable(self._form))

    def _request(self) -> None:
        if not self._form:
            return
        self._values = self._form.values()
        try:
            step = make_step(self._operation, **self._values)
        except OperationError as error:
            self.show_problem(str(error))
            return
        self._error.hide()
        self.preview_requested.emit(step, self._editing.uid if self._editing else None)

    def show_problem(self, text: str) -> None:
        self._error.setText(text)
        self._error.show()
