"""Importação de CSV, Excel e JSON com prévia das opções escolhidas."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QTableWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.pipeline import Step, make_step
from ..core.project import ImportedData
from ..core.tasks import TaskContext
from ..core.values import amount
from ..io.csv_reader import DELIMITERS, ENCODINGS
from ..io.excel_reader import list_sheets
from ..io.files import initial_source, read_file
from ..io.json_reader import find_record_paths
from .session import OpenDataset, Session, open_dataset
from .table import FrameModel, simple_table
from .tasks import LatestTask, TaskIndicator
from .theme import PADDING
from .widgets import (
    Spin,
    button,
    check_item,
    combo,
    fit_to_screen,
    label,
    mapping_table,
    scrollable,
    set_role,
    text_item,
)

PREVIEW_ROWS = 200
CONVERSIONS = {
    "": "Manter como lido",
    "date_dmy": "Data, dia primeiro",
    "date_mdy": "Data, mês primeiro",
    "date_ymd": "Data, ano primeiro",
    "number_br": "Número 1.234,56",
    "number_us": "Número 1,234.56",
    "boolean": "Verdadeiro ou falso",
}


def probe(path: Path) -> dict[str, Any]:
    """Opções iniciais do arquivo, mais as escolhas que ele oferece. Roda fora da tela."""
    source = initial_source(path)
    found: dict[str, Any] = {"source": source}
    if source["kind"] == "xlsx":
        found["sheets"] = list_sheets(path)
    elif source["kind"] == "json" and not source["lines"]:
        found["paths"] = find_record_paths(path)
    return found


def conversion_steps(choices: dict[str, tuple[bool, str]]) -> list[Step]:
    """As conversões viram etapas do pipeline: ficam visíveis, editáveis e reversíveis."""
    groups: dict[str, list[str]] = {}
    for name, (included, conversion) in choices.items():
        if included and conversion:
            groups.setdefault(conversion, []).append(name)
    steps = []
    for conversion, columns in groups.items():
        kind, _, detail = conversion.partition("_")
        if kind == "date":
            steps.append(make_step("convert_dates", columns=columns, order=detail))
        elif kind == "number":
            steps.append(make_step("convert_numbers", columns=columns, style=detail))
        else:
            steps.append(make_step("convert_boolean", columns=columns))
    return steps


class ImportDialog(QDialog):
    imported = Signal(list)

    def __init__(self, session: Session, found: dict[str, Any], parent: QWidget) -> None:
        super().__init__(parent)
        self._session = session
        base = found["source"]
        self._kind = base["kind"]
        path = Path(base["path"])
        self.setWindowTitle(f"Importar {path.name}")
        self._latest = LatestTask(session.runner, self)
        self._loading = False
        self._sheet = base.get("sheet", "") or ""
        self._sources: dict[str, dict[str, Any]] = {self._sheet: dict(base)}
        self._choices: dict[str, dict[str, tuple[bool, str]]] = {}
        self._list_fields: set[str] = set()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(350)
        self._timer.timeout.connect(self.refresh)

        side = QWidget()
        self._form = QFormLayout(side)
        self._form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        self._form.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        self._form.setVerticalSpacing(6)
        self._readers: dict[str, Any] = {}
        self._setters: dict[str, Any] = {}
        self._build_options(found)

        self._scope = label("Lendo o arquivo…", "muted", wrap=True)
        self._scope.setContentsMargins(4, 2, 4, 8)
        self._model = FrameModel(self)
        self._table = simple_table(self._model)
        self._columns: QTableWidget = mapping_table(["Importar", "Coluna", "Converter para"])
        header = self._columns.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self._columns.setColumnWidth(2, 200)
        self._columns.itemChanged.connect(self._update_button)
        self._tabs = QTabWidget()
        self._tabs.addTab(self._table, "Prévia")
        self._tabs.addTab(self._columns, "Colunas e tipos")
        right = QWidget()
        body = QVBoxLayout(right)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._scope)
        body.addWidget(self._tabs, 1)

        splitter = QSplitter()
        splitter.addWidget(scrollable(side, as_panel=True))
        splitter.addWidget(right)
        splitter.setSizes([270, 700])
        splitter.setStretchFactor(1, 1)
        self._import = button("Importar", self.start_import, primary=True)
        self._import.setEnabled(False)
        self._import.setDefault(True)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addWidget(TaskIndicator(session.runner))
        actions.addStretch()
        actions.addWidget(button("Cancelar", self.reject))
        actions.addWidget(self._import)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        layout.setSpacing(PADDING)
        layout.addWidget(splitter, 1)
        layout.addLayout(actions)
        fit_to_screen(self, 980, 620)
        self.refresh()

    # --- opções ---

    def _build_options(self, found: dict[str, Any]) -> None:
        source = found["source"]
        if self._kind == "csv":
            self._add_choice("encoding", "Codificação", ENCODINGS, source)
            self._delimiter = combo(DELIMITERS | {"other": "Outro"})
            self._other = QLineEdit()
            self._other.setMaxLength(1)
            self._other.setMaximumWidth(50)
            self._other.setAccessibleName("Outro separador")
            line = QHBoxLayout()
            line.addWidget(self._delimiter, 1)
            line.addWidget(self._other)
            self._delimiter.setAccessibleName("Separador")
            self._form.addRow(label("Separador", "muted"), line)
            known = source["delimiter"] in DELIMITERS
            self._delimiter.setCurrentIndex(
                self._delimiter.findData(source["delimiter"] if known else "other")
            )
            self._other.setText("" if known else source["delimiter"])
            self._other.setVisible(not known)
            self._delimiter.currentIndexChanged.connect(self._delimiter_changed)
            self._other.textChanged.connect(self._changed)
            self._readers["delimiter"] = lambda: (
                self._other.text()
                if self._delimiter.currentData() == "other"
                else self._delimiter.currentData()
            )
            self._add_choice(
                "quote",
                "Delimitador de texto",
                {'"': 'Aspas duplas (")', "'": "Aspas simples (')", "": "Nenhum"},
                source,
            )
        elif self._kind == "xlsx":
            self._sheets = QListWidget()
            self._sheets.setAccessibleName("Planilhas")
            for title in found["sheets"]:
                item = QListWidgetItem(title)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if title == self._sheet else Qt.CheckState.Unchecked
                )
                self._sheets.addItem(item)
            self._sheets.setCurrentRow(0)
            self._sheets.setMaximumHeight(110)
            self._sheets.currentTextChanged.connect(self._switch_sheet)
            self._sheets.itemChanged.connect(lambda _: self._update_button())
            self._form.addRow(label("Planilhas a importar", "muted"), self._sheets)
        if self._kind == "json":
            self._add_flag("lines", "Um objeto por linha (JSON Lines)", source, False)
            if found.get("paths"):
                self._add_choice(
                    "path_to_records",
                    "Lista de registros",
                    {p: f"{p or 'raiz do arquivo'} ({n:n})" for p, n in found["paths"]},
                    source,
                )
            self._add_flag("flatten", "Expandir objetos aninhados em colunas", source, True)
            self._explode = combo({"": "Manter listas como texto JSON"})
            self._explode.setAccessibleName("Expandir lista em linhas")
            self._explode.currentIndexChanged.connect(self._changed)
            self._readers["explode"] = lambda: self._explode.currentData() or None
            self._form.addRow(label("Expandir lista em linhas", "muted"), self._explode)
            self._form.addRow(
                label(
                    "Expandir uma lista multiplica os registros; a contagem é informada na prévia.",
                    "muted",
                    wrap=True,
                )
            )
            return
        self._add_number("header_row", "Linha do cabeçalho (0: sem cabeçalho)", source, 1)
        self._add_number("skip_rows", "Linhas ignoradas após o cabeçalho", source, 0)
        if self._kind == "csv":
            self._add_choice(
                "bad_rows",
                "Linhas com número de campos diferente",
                {"reject": "Rejeitar e listar", "keep": "Importar e sinalizar"},
                source,
            )
        else:
            self._add_choice(
                "formulas",
                "Células com fórmula",
                {"result": "Último resultado salvo", "text": "Texto da fórmula"},
                source,
            )
            self._add_flag("skip_hidden", "Ignorar linhas ocultas", source, False)
            self._add_flag("fill_merged", "Repetir valor em células mescladas", source, False)
        self._add_flag("empty_as_null", "Ler texto vazio como nulo", source, True)
        markers = QLineEdit()
        markers.setPlaceholderText("Exemplo: NA, N/A, NULL")
        markers.setAccessibleName("Marcadores lidos como nulo")
        markers.textChanged.connect(self._changed)
        self._readers["null_markers"] = lambda: [
            m.strip() for m in markers.text().split(",") if m.strip()
        ]
        self._setters["null_markers"] = lambda value: markers.setText(", ".join(value or []))
        self._form.addRow(label("Marcadores lidos como nulo", "muted"), markers)

    def _add_choice(self, key: str, caption: str, items: dict, source: dict) -> None:
        box = combo(items, source.get(key, next(iter(items))))
        box.setAccessibleName(caption)
        box.currentIndexChanged.connect(self._changed)
        self._readers[key] = box.currentData
        self._setters[key] = lambda value: box.setCurrentIndex(max(box.findData(value), 0))
        self._form.addRow(label(caption, "muted"), box)

    def _add_flag(self, key: str, caption: str, source: dict, default: bool) -> None:
        check = QCheckBox(caption)
        check.setChecked(source.get(key, default))
        check.toggled.connect(self._changed)
        self._readers[key] = check.isChecked
        self._setters[key] = lambda value: check.setChecked(default if value is None else value)
        self._form.addRow(check)

    def _add_number(self, key: str, caption: str, source: dict, default: int) -> None:
        spin = Spin()
        spin.setRange(0, 100_000)
        spin.setValue(source.get(key, default))
        spin.setAccessibleName(caption)
        spin.valueChanged.connect(self._changed)
        self._readers[key] = spin.value
        self._setters[key] = lambda value: spin.setValue(default if value is None else value)
        self._form.addRow(label(caption, "muted"), spin)

    def _delimiter_changed(self) -> None:
        self._other.setVisible(self._delimiter.currentData() == "other")
        self._changed()

    def _changed(self) -> None:
        if not self._loading:
            self._import.setEnabled(False)
            self._timer.start()

    def _switch_sheet(self, title: str) -> None:
        self._sources[self._sheet] = self._current_source()
        self._store_choices()
        previous = self._sources.get(title) or {**self._sources[self._sheet], "sheet": title}
        self._sheet = title
        self._sources[title] = previous
        self._loading = True
        for key, setter in self._setters.items():
            setter(previous.get(key))
        self._loading = False
        self._columns.setRowCount(0)
        self.refresh()

    def _current_source(self) -> dict[str, Any]:
        source = self._sources[self._sheet] | {k: read() for k, read in self._readers.items()}
        if self._kind == "json" and source["lines"]:
            source.pop("path_to_records", None)
        return source

    # --- prévia ---

    def refresh(self) -> None:
        self._timer.stop()
        self._store_choices()
        source = self._current_source() | {"columns": None}
        self._sources[self._sheet] = source
        self._import.setEnabled(False)
        self._latest.request(
            "Lendo prévia",
            lambda context: read_file(source, PREVIEW_ROWS, context),
            self._show,
            self._show_failure,
        )

    def _show(self, data: ImportedData) -> None:
        self._model.set_frame(data.df)
        self._table.fit_columns(240)
        if data.truncated:
            text = (
                f"Prévia com os primeiros {len(data.df)} registros. O arquivo tem mais, e "
                "problemas adiante só aparecem na importação."
            )
        else:
            text = f"O arquivo inteiro está na prévia: {amount(len(data.df), 'registro', 'registros')}."
        text += f" {amount(len(data.df.columns), 'coluna', 'colunas')}."
        if data.rejected:
            line, reason, _ = data.rejected[0]
            text += f"\n{amount(len(data.rejected), 'linha rejeitada', 'linhas rejeitadas')} até aqui. Linha {line}: {reason}."
        self._set_scope("\n".join([text, *data.notes[:3]]), "warning" if data.rejected else "muted")
        self._fill_columns(list(data.df.columns))
        if self._kind == "json" and not self._explode.currentData():
            self._offer_lists(data)
        self._update_button()

    def _show_failure(self, message: str) -> None:
        self._model.set_frame(self._model.df.iloc[:0, :0])
        self._columns.setRowCount(0)
        self._set_scope(message, "error")
        self._update_button()

    def _set_scope(self, text: str, role: str) -> None:
        self._scope.setText(text)
        set_role(self._scope, role)

    def _offer_lists(self, data: ImportedData) -> None:
        """Listas aninhadas aparecem na prévia como texto JSON iniciado por colchete."""
        fields = [
            name
            for name in data.df.columns
            if any(isinstance(v, str) and v.startswith("[") for v in data.df[name])
        ]
        self._explode.blockSignals(True)
        while self._explode.count() > 1:
            self._explode.removeItem(1)
        for name in fields:
            self._explode.addItem(name, name)
        self._explode.setEnabled(bool(fields))
        self._explode.blockSignals(False)

    # --- colunas ---

    def _fill_columns(self, names: list[str]) -> None:
        saved = self._choices.get(self._sheet, {})
        self._columns.blockSignals(True)
        self._columns.setRowCount(len(names))
        for row, name in enumerate(names):
            included, conversion = saved.get(name, (True, ""))
            self._columns.setItem(row, 0, check_item(included, f"Importar {name}"))
            self._columns.setItem(row, 1, text_item(name))
            box = combo(CONVERSIONS, conversion)
            box.setAccessibleName(f"Conversão de {name}")
            self._columns.setCellWidget(row, 2, box)
        self._columns.blockSignals(False)

    def _store_choices(self) -> None:
        if self._columns.rowCount():
            self._choices[self._sheet] = {
                self._columns.item(row, 1).text(): (
                    self._columns.item(row, 0).checkState() == Qt.CheckState.Checked,
                    self._columns.cellWidget(row, 2).currentData(),
                )
                for row in range(self._columns.rowCount())
            }

    def _chosen_sheets(self) -> list[str]:
        if self._kind != "xlsx":
            return [self._sheet]
        items = (self._sheets.item(i) for i in range(self._sheets.count()))
        return [i.text() for i in items if i.checkState() == Qt.CheckState.Checked]

    def _update_button(self) -> None:
        ready = len(self._model.df) > 0 and any(
            self._columns.item(row, 0).checkState() == Qt.CheckState.Checked
            for row in range(self._columns.rowCount())
        )
        sheets = self._chosen_sheets()
        self._import.setEnabled(ready and bool(sheets) and not self._timer.isActive())
        self._import.setText(f"Importar {len(sheets)} planilhas" if len(sheets) > 1 else "Importar")

    def start_import(self) -> None:
        self._store_choices()
        self._sources[self._sheet] = self._current_source()
        jobs = []
        for sheet in self._chosen_sheets():
            source = dict(
                self._sources.get(sheet) or {**self._sources[self._sheet], "sheet": sheet}
            )
            choices = self._choices.get(sheet, {})
            kept = [name for name, (included, _) in choices.items() if included]
            source["columns"] = kept if len(kept) < len(choices) else None
            jobs.append((source, conversion_steps(choices)))

        def work(context: TaskContext) -> list[OpenDataset]:
            return [
                open_dataset(read_file(source, None, context), steps, context=context)
                for source, steps in jobs
            ]

        def done(items: list[OpenDataset]) -> None:
            self.accept()
            self.imported.emit(items)

        def failed(message: str) -> None:
            self._import.setEnabled(True)
            self._set_scope(message, "error")

        if self._session.runner.run("Importando", work, done, failed):
            self._import.setEnabled(False)

    def done(self, code: int) -> None:
        self._latest.stop()
        self._timer.stop()
        if code != QDialog.DialogCode.Accepted:
            self._session.runner.cancel()
        super().done(code)
