"""Painéis de apoio da área de dados: etapas, coluna selecionada e inconsistências."""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, Qt, Signal
from PySide6.QtWidgets import (
    QFormLayout,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.operations import OPERATIONS
from ..core.pipeline import Step
from ..core.quality import ASSIGNABLE, TYPE_LABELS, ColumnProfile, storage_type
from ..core.values import amount, format_value
from .session import Session
from .table import SimpleFrameModel, format_moment, simple_table
from .theme import PADDING
from .widgets import combo, label, panel, scrollable, tool_button

_SOURCE_KINDS = {
    "csv": "CSV",
    "xlsx": "Excel",
    "json": "JSON",
    "sqlite": "SQLite",
    "postgresql": "PostgreSQL",
}
_SOURCE_OPTIONS = {
    "path": "Arquivo",
    "encoding": "Codificação",
    "delimiter": "Separador",
    "header_row": "Linha do cabeçalho",
    "skip_rows": "Linhas ignoradas",
    "sheet": "Planilha",
    "formulas": "Fórmulas",
    "schema": "Schema",
    "table": "Tabela",
    "path_to_records": "Caminho dos registros",
}


class StepsPanel(QWidget):
    edit_requested = Signal(object, int)
    toggle_requested = Signal(object)
    remove_requested = Signal(object)

    def __init__(self, session: Session) -> None:
        super().__init__()
        panel(self)
        self._session = session
        self.list = QListWidget()
        self.list.setObjectName("plain")
        self.list.setAccessibleName("Etapas aplicadas")
        self.list.setMinimumHeight(70)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self._show_details)
        self.list.itemDoubleClicked.connect(lambda _: self._emit_edit())
        self._details = label(role="muted", wrap=True)
        self._details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._details.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._details.setContentsMargins(6, 0, 0, 0)
        self._edit = tool_button("edit", "Editar regra da etapa", self._emit_edit)
        self._toggle = tool_button("toggle", "Ativar ou desativar a etapa", self._emit_toggle)
        self._remove = tool_button("remove", "Remover etapa", self._emit_remove)
        actions = QHBoxLayout()
        for widget in (self._edit, self._toggle, self._remove):
            actions.addWidget(widget)
        actions.addStretch()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(self.list, 3)
        layout.addLayout(actions)
        layout.addWidget(scrollable(self._details), 2)
        self.refresh()

    def refresh(self) -> None:
        self.list.clear()
        item = self._session.current
        if item:
            source = item.dataset.source
            origin = item.dataset.source_path
            name = origin.name if origin else source.get("table", item.dataset.name)
            self.list.addItem(f"1. Importar {name}")
            reports = {r.step.uid: r for r in item.result.reports}
            for number, step in enumerate(item.dataset.pipeline.steps, start=2):
                text = f"{number}. {step.title}"
                if not step.enabled:
                    text += " (desativada)"
                entry = QListWidgetItem(text)
                entry.setData(Qt.ItemDataRole.UserRole, step)
                entry.setToolTip(text)
                if not step.enabled:
                    font = entry.font()
                    font.setItalic(True)
                    entry.setFont(font)
                report = reports.get(step.uid)
                if report is not None and len(report.issues):
                    entry.setText(f"{number}. △ {len(report.issues):n}  {step.title}")
                self.list.addItem(entry)
            self.list.setCurrentRow(self.list.count() - 1)
        self._show_details()

    def _current_step(self) -> Step | None:
        entry = self.list.currentItem()
        return entry.data(Qt.ItemDataRole.UserRole) if entry else None

    def _show_details(self) -> None:
        step = self._current_step()
        for widget in (self._edit, self._toggle, self._remove):
            widget.setEnabled(step is not None)
        item = self._session.current
        if item is None:
            self._details.setText("As etapas aplicadas aparecem aqui, na ordem de execução.")
            return
        if step is None:
            dataset = item.dataset
            lines = [
                f"Origem: {_SOURCE_KINDS.get(dataset.source.get('kind'), '')}",
                f"Importada em {format_moment(dataset.imported_at)}",
                amount(
                    len(dataset.original),
                    "registro preservado como na origem",
                    "registros preservados como na origem",
                ),
            ]
            for key, name in _SOURCE_OPTIONS.items():
                value = dataset.source.get(key)
                if key == "path":
                    value = item.dataset.source_path and item.dataset.source_path.name
                if value not in (None, ""):
                    lines.append(f"{name}: {'Tabulação' if value == chr(9) else value}")
            if dataset.rejected:
                lines.append(
                    f"{amount(len(dataset.rejected), 'linha rejeitada', 'linhas rejeitadas')}:"
                )
                lines += [f"  linha {n}: {reason}" for n, reason, _ in dataset.rejected[:20]]
                if len(dataset.rejected) > 20:
                    lines.append("  … lista completa em Relatórios")
            lines += dataset.notes
            self._details.setText("\n".join(lines))
            self._details.setToolTip(str(dataset.source_path or ""))
            return
        self._details.setToolTip("")
        operation = OPERATIONS[step.operation]
        lines = [operation.label]
        for param in operation.params:
            value = step.params[param.name]
            if param.kind == "choice":
                value = param.choices[value]
            elif isinstance(value, bool):
                value = "sim" if value else "não"
            elif isinstance(value, list):
                value = ", ".join(map(str, value[:30])) + ("…" if len(value) > 30 else "")
            lines.append(f"{param.label}: {'—' if value in (None, '') else value}")
        for report in item.result.reports:
            if report.step.uid == step.uid:
                if report.note:
                    lines.append(report.note)
                if len(report.issues):
                    lines.append(
                        amount(
                            len(report.issues),
                            "valor com problema mantido como estava",
                            "valores com problema mantidos como estavam",
                        )
                    )
        self._details.setText("\n".join(lines))

    def _emit_edit(self) -> None:
        if step := self._current_step():
            self.edit_requested.emit(step, self.list.currentRow() + 1)

    def _emit_toggle(self) -> None:
        if step := self._current_step():
            self.toggle_requested.emit(step)

    def _emit_remove(self) -> None:
        if step := self._current_step():
            self.remove_requested.emit(step)


class ColumnPanel(QWidget):
    """Propriedades da coluna selecionada na tabela."""

    type_assigned = Signal(str, object)

    def __init__(self, session: Session) -> None:
        super().__init__()
        panel(self)
        self._session = session
        self._column: str | None = None
        self._title = label(role="heading", wrap=True)
        self._assign = combo({"": "Automático"} | {k: TYPE_LABELS[k] for k in ASSIGNABLE})
        self._assign.setAccessibleName("Validar coluna como")
        self._assign.activated.connect(self._assigned)
        self._form = QFormLayout()
        self._form.setVerticalSpacing(5)
        self._form.setHorizontalSpacing(14)
        self._notes = label(role="muted", wrap=True)
        body = QWidget()
        column = QVBoxLayout(body)
        column.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        column.setSpacing(8)
        column.addWidget(self._title)
        assign = QFormLayout()
        assign.addRow(label("Validar como", "muted"), self._assign)
        column.addLayout(assign)
        column.addLayout(self._form)
        column.addWidget(self._notes)
        column.addStretch()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scrollable(body))
        self.show_column(None)

    def show_column(self, name: str | None) -> None:
        item = self._session.current
        self._column = name if item and name in item.df.columns else None
        while self._form.rowCount():
            self._form.removeRow(0)
        self._assign.setEnabled(self._column is not None)
        if self._column is None:
            self._title.setText("Nenhuma coluna selecionada")
            self._notes.setText(
                "Clique numa célula para ver tipo, preenchimento e valores da coluna."
            )
            return
        self._title.setText(self._column)
        assigned = item.dataset.assigned_types.get(self._column, "")
        self._assign.setCurrentIndex(self._assign.findData(assigned))
        profile = None
        if item.quality:
            profile = next((c for c in item.quality.columns if c.name == self._column), None)
        if profile is None:
            kind = storage_type(item.df[self._column].tolist())
            self._form.addRow(label("Tipo atual", "muted"), label(TYPE_LABELS[kind]))
            self._notes.setText("Use Dados > Analisar qualidade para ver as demais informações.")
            return
        for caption, value in _describe(profile):
            self._form.addRow(label(caption, "muted"), label(value, wrap=True))
        notes = [profile.hint] if profile.hint else []
        if profile.examples:
            notes.append("Exemplos com problema:\n" + "\n".join(f"  {e}" for e in profile.examples))
        self._notes.setText("\n\n".join(notes))

    def _assigned(self) -> None:
        if self._column:
            self.type_assigned.emit(self._column, self._assign.currentData() or None)


def _describe(p: ColumnProfile) -> list[tuple[str, str]]:
    blanks = f"{p.blank:n}"
    if p.blank_kinds:
        blanks += " (" + ", ".join(f"{n:n} {kind}" for kind, n in p.blank_kinds.items()) + ")"
    rows = [
        ("Tipo atual", TYPE_LABELS[p.stored]),
        ("Recomendado", TYPE_LABELS[p.recommended] + (" (escolhido)" if p.assigned else "")),
        ("Preenchimento", f"{p.filled_percent:.1f}%".replace(".", ",")),
        ("Vazios", blanks),
        ("Distintos", f"{p.distinct:n}" + (" (constante)" if p.constant else "")),
        ("Inválidos", f"{p.invalid:n}"),
        ("Avisos", f"{p.warnings:n}"),
        ("Comprimento", f"{p.min_length} a {p.max_length}"),
    ]
    if p.minimum:
        rows += [("Menor valor", p.minimum[:80]), ("Maior valor", p.maximum[:80])]
    return rows


class IssuesPanel(QWidget):
    located = Signal(object, str)

    def __init__(self, session: Session) -> None:
        super().__init__()
        panel(self)
        self._session = session
        self._severity = combo(
            {
                "main": "Erros e avisos",
                "erro": "Só erros",
                "aviso": "Só avisos",
                "info": "Só informações",
                "all": "Todas",
            },
            "main",
        )
        self._severity.setAccessibleName("Gravidade")
        self._category = combo({"": "Todas as categorias"})
        self._category.setAccessibleName("Categoria")
        self._category.setMinimumContentsLength(18)
        self._count = label(role="muted")
        self._severity.currentIndexChanged.connect(self._filter)
        self._category.currentIndexChanged.connect(self._filter)
        self._model = SimpleFrameModel(self)
        self._table = simple_table(self._model, self._activate)
        self._table.setToolTip("Clique duas vezes para localizar o registro na tabela")
        top = QHBoxLayout()
        top.addWidget(self._severity)
        top.addWidget(self._category)
        top.addWidget(self._count, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        layout.addLayout(top)
        layout.addWidget(self._table, 1)

    def refresh(self) -> None:
        item = self._session.current
        chosen = self._category.currentData()
        self._category.blockSignals(True)
        self._category.clear()
        self._category.addItem("Todas as categorias", "")
        if item:
            for name, count in item.issues.table["category"].value_counts().items():
                self._category.addItem(f"{name} ({count:n})", name)
        self._category.setCurrentIndex(max(self._category.findData(chosen), 0))
        self._category.blockSignals(False)
        self._filter()
        self._table.fit_columns()

    def _filter(self) -> None:
        item = self._session.current
        if item is None:
            self._model.set_frame(self._model.df.iloc[:0])
            self._count.setText("Nenhuma base aberta.")
            return
        table = item.issues.table
        severity, category = self._severity.currentData(), self._category.currentData()
        # Escolher uma categoria mostra tudo dela, inclusive informações.
        if severity == "main" and not category:
            table = table[table["severity"] != "info"]
        elif severity not in ("main", "all"):
            table = table[table["severity"] == severity]
        if category:
            table = table[table["category"] == category]
        self._model.set_frame(
            table.rename(
                columns={
                    "row": "Registro",
                    "column": "Coluna",
                    "category": "Categoria",
                    "severity": "Gravidade",
                    "reason": "Motivo",
                    "value": "Valor",
                    "suggestion": "Sugestão",
                }
            )
        )
        text = f"{len(table):n} de {len(item.issues.table):n} ocorrências"
        if item.quality is None:
            text += " (somente importação e etapas; qualidade ainda não analisada)"
        self._count.setText(text)

    def _activate(self, index: QModelIndex) -> None:
        row = self._model.order[index.row()]
        record = self._model.df.iloc[row]
        self.located.emit(record["Registro"], format_value(record["Coluna"]))
