"""Exportação da base para arquivo."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QRadioButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.tasks import TaskContext
from ..core.values import amount
from ..database.migration import ColumnMap
from ..database.schema import CREATE_TYPES, suggest_type
from ..database.sql_script import DIALECTS, ScriptOptions, export_sql
from ..io.csv_reader import DELIMITERS
from ..io.writers import DATE_FORMATS, ExportOptions, ExportResult, export_table
from .dialogs import confirm_replace
from .session import OpenDataset, Session
from .tasks import LatestTask
from .theme import PADDING
from .widgets import (
    ColumnPicker,
    Spin,
    button,
    check_item,
    combo,
    fit_to_screen,
    label,
    mapping_table,
    panel,
    scrollable,
    text_item,
)

FORMATS = {
    ".csv": "CSV",
    ".xlsx": "Excel (XLSX)",
    ".json": "JSON",
    ".jsonl": "JSON Lines",
    ".sql": "Script SQL",
}
_ENCODINGS = {
    "utf-8-sig": "UTF-8 com BOM (abre no Excel)",
    "utf-8": "UTF-8",
    "cp1252": "Windows-1252",
}


@dataclass
class ExportScope:
    """Registros da tela no momento de abrir a janela de exportação."""

    visible: np.ndarray
    selected: list[int]
    filtered: bool


def safe_name(text: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", text).strip(" ._") or "dados"


class ExportDialog(QDialog):
    # Recebe o trabalho pronto: a janela principal executa e informa o resultado.
    confirmed = Signal(object)

    def __init__(
        self, session: Session, item: OpenDataset, scope: ExportScope, parent: QWidget
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Exportar {item.dataset.name}")
        self._session = session
        self._item, self._scope = item, scope
        self._latest = LatestTask(session.runner, self)
        self._types_ready = False
        df = item.df

        self._format = combo(FORMATS, ".csv")
        self._format.setAccessibleName("Formato")
        self._format.currentIndexChanged.connect(self._format_changed)
        self._path = QLineEdit(str(self._default_path(".csv")))
        self._path.setAccessibleName("Arquivo de destino")
        line = QHBoxLayout()
        line.addWidget(self._path, 1)
        line.addWidget(button("Procurar…", self._browse))

        self._rows = QButtonGroup(self)
        scopes = [(f"Base completa ({amount(len(df), 'registro', 'registros')})", True)]
        scopes.append((f"Registros visíveis, na ordem da tela ({len(scope.visible):n})", True))
        scopes.append(
            (f"Registros selecionados ({len(scope.selected):n})", len(scope.selected) > 0)
        )
        left = QWidget()
        form = QVBoxLayout(left)
        form.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        form.setSpacing(6)
        form.addWidget(label("Formato", "muted"))
        form.addWidget(self._format)
        form.addWidget(label("Arquivo", "muted"))
        form.addLayout(line)
        form.addWidget(label("Registros", "muted"))
        for number, (text, enabled) in enumerate(scopes):
            choice = QRadioButton(text)
            choice.setEnabled(enabled)
            self._rows.addButton(choice, number)
            form.addWidget(choice)
        self._rows.button(1 if scope.filtered else 0).setChecked(True)
        if scope.filtered:
            form.addWidget(
                label(
                    "Há filtros ativos: confira qual opção deve ser exportada.",
                    "warning",
                    wrap=True,
                )
            )

        self._csv = {
            "delimiter": combo(DELIMITERS, ";"),
            "encoding": combo(_ENCODINGS, "utf-8-sig"),
            "decimal": combo({",": "Vírgula", ".": "Ponto"}, ","),
        }
        self._date = combo(DATE_FORMATS, "iso")
        self._null = QLineEdit()
        self._null.setPlaceholderText("Vazio")
        self._protect = QCheckBox("Proteger textos que virariam fórmula")
        self._protect.setChecked(True)
        self._protect_hint = label(
            "Textos iniciados por = + - @ recebem um apóstrofo. A quantidade alterada é informada "
            "no fim.",
            "muted",
            wrap=True,
        )
        self._xlsx_hint = label(
            "No Excel, textos são gravados como texto e nunca viram fórmula. A planilha gerada é "
            "uma tabela simples, sem a formatação do arquivo de origem.",
            "muted",
            wrap=True,
        )
        self._table_options = QFormLayout()
        self._table_options.setVerticalSpacing(6)
        self._rows_by_format: list[tuple[QWidget, set[str]]] = []
        for caption, field, formats in (
            ("Separador", self._csv["delimiter"], {".csv"}),
            ("Codificação", self._csv["encoding"], {".csv"}),
            ("Separador decimal", self._csv["decimal"], {".csv"}),
            ("Datas", self._date, {".csv", ".xlsx", ".json", ".jsonl"}),
            ("Texto para nulos", self._null, {".csv", ".xlsx"}),
        ):
            text = label(caption, "muted")
            field.setAccessibleName(caption)
            self._table_options.addRow(text, field)
            self._rows_by_format += [(text, formats), (field, formats)]
        form.addLayout(self._table_options)
        for widget, formats in (
            (self._protect, {".csv"}),
            (self._protect_hint, {".csv"}),
            (self._xlsx_hint, {".xlsx"}),
        ):
            form.addWidget(widget)
            self._rows_by_format.append((widget, formats))
        self._sql_options = self._build_sql_options()
        form.addWidget(self._sql_options)
        self._rows_by_format.append((self._sql_options, {".sql"}))
        form.addStretch()

        self._picker = ColumnPicker(df.columns, df.columns, movable=True)
        columns = QWidget()
        column_layout = QVBoxLayout(columns)
        column_layout.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        column_layout.addWidget(label("Colunas (arraste para mudar a ordem)", "muted"))
        column_layout.addWidget(self._picker, 1)
        self._sql_table = mapping_table(["Incluir", "Coluna", "Tipo", "Chave", "Único", "Não nulo"])
        header = self._sql_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self._sql_table.setColumnWidth(2, 140)
        self._right = panel(QStackedWidget())
        self._right.addWidget(columns)
        structure = QWidget()
        structure_layout = QVBoxLayout(structure)
        structure_layout.setContentsMargins(8, 8, 8, 8)
        structure_layout.addWidget(self._sql_table)
        self._right.addWidget(structure)

        splitter = QSplitter()
        splitter.addWidget(scrollable(left, as_panel=True))
        splitter.addWidget(self._right)
        splitter.setSizes([400, 500])
        self._error = label(role="error", wrap=True)
        self._export = button("Exportar", self._confirm, primary=True)
        self._export.setDefault(True)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addWidget(self._error, 1)
        actions.addWidget(button("Cancelar", self.reject))
        actions.addWidget(self._export)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        layout.setSpacing(PADDING)
        layout.addWidget(splitter, 1)
        layout.addLayout(actions)
        fit_to_screen(self, 940, 600)
        self._format_changed()

    def _build_sql_options(self) -> QWidget:
        self._dialect = combo(DIALECTS, "sqlite")
        self._table_name = QLineEdit(
            re.sub(r"\W+", "_", self._item.dataset.name).strip("_").lower()
        )
        self._schema = QLineEdit()
        self._schema.setPlaceholderText("Opcional")
        self._batch = Spin()
        self._batch.setRange(1, 10_000)
        self._batch.setValue(500)
        self._create = QCheckBox("Incluir CREATE TABLE")
        self._insert = QCheckBox("Incluir INSERT")
        for check in (self._create, self._insert):
            check.setChecked(True)
        holder = QWidget()
        form = QFormLayout(holder)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(6)
        for caption, field in (
            ("Dialeto", self._dialect),
            ("Tabela", self._table_name),
            ("Schema", self._schema),
            ("Registros por INSERT", self._batch),
        ):
            field.setAccessibleName(caption)
            form.addRow(label(caption, "muted"), field)
        form.addRow(self._create)
        form.addRow(self._insert)
        form.addRow(
            label(
                "O arquivo é só gerado, nada é executado em banco. Não inclui DROP TABLE. "
                "NUMERIC(p,e) e VARCHAR(n) podem ser digitados no tipo.",
                "muted",
                wrap=True,
            )
        )
        self._dialect.currentIndexChanged.connect(
            lambda: self._schema.setEnabled(self._dialect.currentData() == "postgresql")
        )
        self._schema.setEnabled(False)
        return holder

    def _default_path(self, suffix: str) -> Path:
        source = self._item.dataset.source_path
        folder = source.parent if source and source.parent.is_dir() else Path.home()
        return folder / f"{safe_name(self._item.dataset.name)}_tratado{suffix}"

    def _format_changed(self) -> None:
        suffix = self._format.currentData()
        text = self._path.text().strip()
        if text:
            self._path.setText(str(Path(text).with_suffix(suffix)))
        for widget, formats in self._rows_by_format:
            widget.setVisible(suffix in formats)
        self._right.setCurrentIndex(1 if suffix == ".sql" else 0)
        self._export.setEnabled(suffix != ".sql" or self._types_ready)
        if suffix == ".sql" and not self._types_ready:
            df = self._item.df
            self._latest.request(
                "Sugerindo tipos",
                lambda _: {name: suggest_type(df[name]) for name in df.columns},
                self._fill_types,
                self._error.setText,
            )

    def _fill_types(self, types: dict[str, str]) -> None:
        self._sql_table.setRowCount(len(types))
        for row, (name, kind) in enumerate(types.items()):
            self._sql_table.setItem(row, 0, check_item(True, f"Incluir {name}"))
            self._sql_table.setItem(row, 1, text_item(name))
            box = combo(CREATE_TYPES)
            box.setEditable(True)
            box.setCurrentText(kind)
            box.setAccessibleName(f"Tipo de {name}")
            self._sql_table.setCellWidget(row, 2, box)
            for column, tip in ((3, "Chave primária"), (4, "Valor único"), (5, "Não aceita nulo")):
                self._sql_table.setItem(row, column, check_item(False, f"{tip}: {name}"))
        self._types_ready = True
        self._export.setEnabled(True)

    def _browse(self) -> None:
        suffix = self._format.currentData()
        name, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar para",
            self._path.text(),
            f"{FORMATS[suffix]} (*{suffix})",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if name:
            path = Path(name)
            self._path.setText(str(path if path.suffix.lower() == suffix else Path(name + suffix)))

    def _script_options(self) -> ScriptOptions:
        def checked(row: int, column: int) -> bool:
            return self._sql_table.item(row, column).checkState() == Qt.CheckState.Checked

        rows = [r for r in range(self._sql_table.rowCount()) if checked(r, 0)]

        def name(row: int) -> str:
            return self._sql_table.item(row, 1).text()

        return ScriptOptions(
            dialect=self._dialect.currentData(),
            table=self._table_name.text().strip(),
            schema=self._schema.text().strip(),
            columns=[
                ColumnMap(
                    name(r),
                    name(r),
                    self._sql_table.cellWidget(r, 2).currentText(),
                    nullable=not checked(r, 5),
                )
                for r in rows
            ],
            primary_key=[name(r) for r in rows if checked(r, 3)],
            uniques=[[name(r)] for r in rows if checked(r, 4)],
            include_create=self._create.isChecked(),
            include_insert=self._insert.isChecked(),
            batch_size=self._batch.value(),
        )

    def _confirm(self) -> None:
        text, suffix = self._path.text().strip(), self._format.currentData()
        path = Path(text)
        if not text or not path.is_absolute() or not path.parent.is_dir():
            self._error.setText("Escolha um arquivo numa pasta que já existe.")
            return
        if path.suffix.lower() != suffix:
            path = path.with_name(path.name + suffix)
        columns = self._picker.selected
        if suffix != ".sql" and not columns:
            self._error.setText("Marque ao menos uma coluna.")
            return
        if path.exists() and not confirm_replace(self, path):
            return
        scope, df = self._rows.checkedId(), self._item.df
        title, protected = self._item.dataset.name, self._session.source_paths
        visible, selected = self._scope.visible, self._scope.selected
        script = self._script_options() if suffix == ".sql" else None
        options = ExportOptions(
            columns=columns,
            encoding=self._csv["encoding"].currentData(),
            delimiter=self._csv["delimiter"].currentData(),
            decimal_separator=self._csv["decimal"].currentData(),
            date_format=self._date.currentData(),
            null_text=self._null.text(),
            protect_formulas=self._protect.isChecked(),
        )

        def work(context: TaskContext) -> ExportResult:
            rows = df if scope == 0 else df.iloc[visible] if scope == 1 else df.loc[selected]
            if script:
                return export_sql(rows, path, script, protected, context)
            return export_table(rows, path, options, protected, context, title)

        self.accept()
        self.confirmed.emit(work)

    def done(self, code: int) -> None:
        self._latest.stop()
        super().done(code)
