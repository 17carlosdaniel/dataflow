"""Formulário de conexão e consulta a bancos SQLite e PostgreSQL."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.project import ImportedData
from ..core.tasks import TaskContext
from ..core.values import amount, frame_from_columns
from ..database.base import Database
from ..database.postgres import SSL_MODES, PostgresDatabase, PostgresSettings
from ..database.schema import DatabaseError, TableInfo
from ..database.sqlite import SqliteDatabase
from .session import OpenDataset, Session, open_dataset
from .table import FrameModel, SimpleFrameModel, simple_table
from .tasks import LatestTask, TaskIndicator
from .theme import PADDING
from .widgets import (
    Spin,
    button,
    combo,
    fit_to_screen,
    label,
    refit_tabs,
    scrollable,
    set_primary,
    set_role,
)

DATABASES = {"sqlite": "SQLite (arquivo local)", "postgresql": "PostgreSQL"}
_SAMPLE_ROWS = 100


@dataclass(eq=False)
class Connector:
    """Sabe abrir conexões. Cada tarefa abre e fecha a sua."""

    kind: str
    path: Path | None = None
    settings: PostgresSettings | None = None

    def open(self, read_only: bool = True) -> Database:
        if self.kind == "sqlite":
            return SqliteDatabase(self.path, read_only)
        return PostgresDatabase(self.settings, read_only)

    @property
    def origin(self) -> dict[str, object]:
        """Identificação gravada no projeto: nunca inclui a senha."""
        if self.kind == "sqlite":
            return {}
        s = self.settings
        return {
            "host": s.host,
            "port": s.port,
            "database": s.database,
            "user": s.user,
            "sslmode": s.sslmode,
        }

    def read(
        self, schema: str, table: str, limit: int | None, context: TaskContext
    ) -> ImportedData:
        db = self.open()
        try:
            data = db.read_table(schema, table, limit, context)
        finally:
            db.close()
        data.source |= self.origin
        return data

    def catalog(self) -> Catalog:
        db = self.open()
        try:
            if self.kind == "sqlite":
                name = db.path.name + ("" if db.exists else " será criado ao executar")
                return Catalog(name, {"": db.list_tables()})
            tables = {schema: db.list_tables(schema) for schema in db.list_schemas()}
            return Catalog(f"PostgreSQL {db.server_version()}", tables)
        finally:
            db.close()

    def table(self, schema: str, table: str) -> TableInfo:
        db = self.open()
        try:
            info = db.table_info(schema, table)
        finally:
            db.close()
        if info is None:
            raise DatabaseError(f"A tabela “{table}” não existe.")
        return info


@dataclass
class Catalog:
    description: str
    tables: dict[str, list[str]]


class ConnectionForm(QWidget):
    changed = Signal()

    def __init__(self, session: Session, allow_new: bool = False) -> None:
        super().__init__()
        self._session = session
        self._allow_new = allow_new
        self.kind = combo(DATABASES, "sqlite")
        self.kind.setAccessibleName("Banco")
        self.path = QLineEdit()
        self.path.setPlaceholderText("Arquivo .db ou .sqlite")
        self.path.setAccessibleName("Arquivo do banco SQLite")
        local = QWidget()
        local_layout = QVBoxLayout(local)
        local_layout.setContentsMargins(0, 0, 0, 0)
        line = QHBoxLayout()
        line.addWidget(self.path, 1)
        line.addWidget(button("Procurar…", self._browse))
        local_layout.addLayout(line)
        if allow_new:
            local_layout.addWidget(
                label(
                    "Digite um nome novo para criar o arquivo. Ele só é criado ao executar.",
                    "muted",
                    wrap=True,
                )
            )
        local_layout.addStretch()

        saved = session.postgres
        self.host = QLineEdit(saved.host)
        self.port = Spin()
        self.port.setRange(1, 65535)
        self.port.setValue(saved.port)
        self.database = QLineEdit(saved.database)
        self.user = QLineEdit(saved.user)
        self.password = QLineEdit(saved.password)
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.sslmode = combo(SSL_MODES, saved.sslmode)
        remote = QWidget()
        form = QFormLayout(remote)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(6)
        for caption, field in (
            ("Host", self.host),
            ("Porta", self.port),
            ("Banco", self.database),
            ("Usuário", self.user),
            ("Senha", self.password),
            ("TLS", self.sslmode),
        ):
            field.setAccessibleName(caption)
            form.addRow(label(caption, "muted"), field)
        form.addRow(label("A senha fica só na memória, até fechar o programa.", "muted", wrap=True))

        self._stack = QStackedWidget()
        self._stack.setObjectName("plain")
        self._stack.addWidget(local)
        self._stack.addWidget(remote)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.kind)
        layout.addWidget(self._stack)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        for edit in (self.path, self.host, self.database, self.user, self.password):
            edit.textChanged.connect(self.changed)
        self.port.valueChanged.connect(self.changed)
        self.sslmode.currentIndexChanged.connect(self.changed)
        self._kind_changed()

    def _kind_changed(self) -> None:
        self._stack.setCurrentIndex(self.kind.currentIndex())
        self._stack.setFixedHeight(self._stack.currentWidget().sizeHint().height() + 4)
        self.changed.emit()

    def set_target(self, kind: str, path: Path | None = None, origin: dict | None = None) -> None:
        self.kind.setCurrentIndex(self.kind.findData(kind))
        if path:
            self.path.setText(str(path))
        if origin:
            self.host.setText(str(origin.get("host", "")))
            port = origin.get("port", 5432)
            self.port.setValue(port if isinstance(port, int) else 5432)
            self.database.setText(str(origin.get("database", "")))
            self.user.setText(str(origin.get("user", "")))
            self.sslmode.setCurrentIndex(max(self.sslmode.findData(origin.get("sslmode")), 0))

    def _browse(self) -> None:
        pattern = "Bancos SQLite (*.db *.sqlite *.sqlite3);;Todos os arquivos (*)"
        if self._allow_new:
            name, _ = QFileDialog.getSaveFileName(
                self,
                "Banco SQLite de destino",
                self.path.text(),
                pattern,
                options=QFileDialog.Option.DontConfirmOverwrite,
            )
        else:
            name, _ = QFileDialog.getOpenFileName(self, "Abrir banco SQLite", "", pattern)
        if name:
            self.path.setText(name)

    def connector(self) -> Connector:
        if self.kind.currentData() == "sqlite":
            text = self.path.text().strip().strip('"')
            if not text:
                raise DatabaseError("Escolha o arquivo do banco SQLite.")
            path = Path(text)
            if not path.exists():
                if not self._allow_new:
                    raise DatabaseError("O arquivo não existe.")
                if not path.parent.is_dir() or not path.is_absolute():
                    raise DatabaseError("Informe o caminho completo, numa pasta que já existe.")
                if not path.suffix:
                    path = path.with_suffix(".db")
            return Connector("sqlite", path)
        settings = PostgresSettings(
            self.host.text().strip(),
            self.port.value(),
            self.database.text().strip(),
            self.user.text().strip(),
            self.password.text(),
            self.sslmode.currentData(),
        )
        if not (settings.host and settings.database and settings.user):
            raise DatabaseError("Informe host, banco e usuário.")
        self._session.postgres = settings
        return Connector("postgresql", settings=settings)


class ReconnectDialog(QDialog):
    """Pede a conexão de bases PostgreSQL ao reabrir um projeto."""

    def __init__(self, session: Session, name: str, origin: dict, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Conectar para reabrir")
        self.connector: Connector | None = None
        self._form = ConnectionForm(session)
        self._form.set_target("postgresql", origin=origin)
        self._form.kind.setEnabled(False)
        self._error = label(role="error", wrap=True)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button("Deixar esta base de fora", self.reject))
        actions.addWidget(button("Continuar", self._confirm, primary=True))
        layout = QVBoxLayout(self)
        layout.addWidget(
            label(f"A base “{name}” vem de um PostgreSQL. Informe a conexão.", wrap=True)
        )
        layout.addWidget(self._form)
        layout.addWidget(self._error)
        layout.addLayout(actions)
        self.setMinimumWidth(420)

    def _confirm(self) -> None:
        try:
            self.connector = self._form.connector()
        except DatabaseError as error:
            self._error.setText(str(error))
        else:
            self.accept()


def structure_frame(info: TableInfo) -> pd.DataFrame:
    single = {u[0] for u in info.uniques if len(u) == 1}
    linked = {c: link.table for link in info.foreign_keys for c in link.columns}
    details = []
    for column in info.columns:
        parts = []
        if column.name in info.primary_key:
            parts.append("chave primária")
        if column.name in single:
            parts.append("único")
        if column.name in linked:
            parts.append(f"referência a {linked[column.name]}")
        if column.has_default:
            parts.append("tem valor padrão")
        if column.generated:
            parts.append("calculada")
        details.append(", ".join(parts))
    return frame_from_columns(
        {
            "Coluna": [c.name for c in info.columns],
            "Tipo": [c.declared or "sem tipo" for c in info.columns],
            "Aceita nulo": ["sim" if c.nullable else "não" for c in info.columns],
            "Restrições": details,
        },
        pd.RangeIndex(len(info.columns)),
    )


class DatabaseDialog(QDialog):
    """Consulta somente leitura: tabelas, estrutura, amostra e importação."""

    imported = Signal(list)

    def __init__(
        self, session: Session, parent: QWidget, kind: str = "sqlite", path: Path | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Importar de banco de dados")
        self._session = session
        self._connector: Connector | None = None
        self._catalog: Catalog | None = None
        self._latest = LatestTask(session.runner, self)

        self.form = ConnectionForm(session)
        self.form.set_target(kind, path)
        self.form.changed.connect(self._reset)
        self._connect = button("Conectar", self.connect_database, primary=True)
        self._status = label(role="muted", wrap=True)
        self._schema = combo([])
        self._schema.setAccessibleName("Schema")
        self._schema.currentIndexChanged.connect(self._list_tables)
        self.tables = QListWidget()
        self.tables.setAccessibleName("Tabelas")
        self.tables.setMinimumHeight(90)
        self.tables.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tables.currentRowChanged.connect(self._show_table)
        self.tables.itemSelectionChanged.connect(self._update_actions)
        side = QWidget()
        left = QVBoxLayout(side)
        left.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        left.addWidget(self.form)
        left.addWidget(self._connect)
        left.addWidget(self._status)
        left.addWidget(self._schema)
        left.addWidget(self.tables, 1)

        self._structure = SimpleFrameModel(self)
        self._sample = FrameModel(self)
        self._structure_table = simple_table(self._structure)
        self._sample_table = simple_table(self._sample)
        self._tabs = QTabWidget()
        self._tabs.addTab(self._structure_table, "Estrutura")
        self._tabs.addTab(self._sample_table, "Amostra")

        self._import = button("Importar", self._import_tables, primary=True)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addWidget(TaskIndicator(session.runner))
        actions.addStretch()
        actions.addWidget(button("Cancelar", self.reject))
        actions.addWidget(self._import)
        splitter = QSplitter()
        splitter.addWidget(scrollable(side, as_panel=True))
        splitter.addWidget(self._tabs)
        splitter.setSizes([320, 620])
        splitter.setStretchFactor(1, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        layout.setSpacing(PADDING)
        layout.addWidget(splitter, 1)
        layout.addLayout(actions)
        fit_to_screen(self, 940, 600)
        self._reset()

    def _reset(self) -> None:
        self._connector = self._catalog = None
        self.tables.clear()
        self._schema.hide()
        self._set_status("")
        self._structure.set_frame(self._structure.df.iloc[:0])
        self._sample.set_frame(self._sample.df.iloc[:0])
        self._update_actions()

    def _set_status(self, text: str, role: str = "muted") -> None:
        self._status.setText(text)
        self._status.setVisible(bool(text))
        set_role(self._status, role)

    def _update_actions(self) -> None:
        count = len(self.tables.selectedItems())
        set_primary(self._connect, self._connector is None)
        self._import.setEnabled(count > 0)
        self._import.setText(
            f"Importar {amount(count, 'tabela', 'tabelas')}" if count > 1 else "Importar tabela"
        )

    def connect_database(self) -> None:
        try:
            connector = self.form.connector()
        except DatabaseError as error:
            self._set_status(str(error), "error")
            return

        def done(catalog: Catalog) -> None:
            self._connector, self._catalog = connector, catalog
            total = sum(map(len, catalog.tables.values()))
            self._set_status(
                f"Conectado: {catalog.description}. {amount(total, 'tabela', 'tabelas')}.",
                "success",
            )
            self._schema.blockSignals(True)
            self._schema.clear()
            for schema in catalog.tables:
                self._schema.addItem(schema, schema)
            self._schema.setCurrentIndex(max(self._schema.findData("public"), 0))
            self._schema.blockSignals(False)
            self._schema.setVisible(connector.kind == "postgresql")
            self._list_tables()

        self._latest.request(
            "Conectando",
            lambda _: connector.catalog(),
            done,
            lambda text: self._set_status(text, "error"),
        )

    def _list_tables(self) -> None:
        self.tables.clear()
        if self._catalog:
            self.tables.addItems(self._catalog.tables.get(self._schema.currentData(), []))
            if self.tables.count():
                self.tables.setCurrentRow(0)
        self._update_actions()

    def _show_table(self, row: int) -> None:
        if row < 0 or not self._connector:
            return
        connector, schema = self._connector, self._schema.currentData() or ""
        table = self.tables.item(row).text()

        def work(context: TaskContext) -> tuple[TableInfo, ImportedData]:
            return connector.table(schema, table), connector.read(
                schema, table, _SAMPLE_ROWS, context
            )

        def done(found: tuple[TableInfo, ImportedData]) -> None:
            info, data = found
            self._structure.set_frame(structure_frame(info))
            self._structure_table.fit_columns()
            self._sample.set_frame(data.df)
            self._sample_table.fit_columns(240)
            size = (
                f"primeiros {len(data.df)}" if data.truncated else f"{len(data.df)}, tabela inteira"
            )
            self._tabs.setTabText(1, f"Amostra ({size})")
            refit_tabs(self._tabs)

        self._latest.request(
            "Lendo estrutura", work, done, lambda text: self._set_status(text, "error")
        )

    def _import_tables(self) -> None:
        connector, schema = self._connector, self._schema.currentData() or ""
        names = [item.text() for item in self.tables.selectedItems()]

        def work(context: TaskContext) -> list[OpenDataset]:
            return [
                open_dataset(connector.read(schema, name, None, context), context=context)
                for name in names
            ]

        def done(items: list[OpenDataset]) -> None:
            self.accept()
            self.imported.emit(items)

        started = self._session.runner.run(
            "Importando", work, done, lambda text: self._set_status(text, "error")
        )
        if not started:
            self._set_status("Aguarde a leitura em andamento e tente de novo.", "warning")

    def done(self, code: int) -> None:
        self._latest.stop()
        if code != QDialog.DialogCode.Accepted:
            self._session.runner.cancel()
        super().done(code)
