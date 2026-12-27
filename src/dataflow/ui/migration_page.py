"""Mapeamento, simulação e execução de migrações."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPlainTextEdit,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.compare import suggest_mapping
from ..core.quality import TYPE_LABELS, storage_type
from ..core.tasks import TaskContext
from ..core.values import amount, empty_issues, frame_from_columns
from ..database.migration import (
    COMMITTED,
    MODES,
    ColumnMap,
    MigrationPlan,
    MigrationResult,
    Simulation,
    execute,
    simulate,
)
from ..database.schema import (
    CREATE_TYPES,
    RULES,
    DatabaseError,
    TableInfo,
    parse_declared_type,
    suggest_type,
)
from . import theme
from .connection import Catalog, ConnectionForm, Connector
from .dialogs import ask
from .session import Session
from .table import SimpleFrameModel, simple_table
from .tasks import LatestTask
from .theme import GAP, PADDING
from .widgets import (
    Spin,
    button,
    check_item,
    combo,
    label,
    mapping_table,
    panel,
    refit_tabs,
    scrollable,
    set_primary,
    set_role,
    text_item,
)

_USE, _KEY, _SOURCE, _KIND, _TARGET, _TYPE, _RULE, _NULL, _STATE = range(9)
_HEADERS = [
    "Usar",
    "Chave",
    "Origem",
    "Tipo atual",
    "Destino",
    "Tipo no destino",
    "Conversão",
    "Aceita nulo",
    "Compatibilidade",
]
_ISSUE_NAMES = {
    "row": "Registro",
    "column": "Coluna",
    "category": "Categoria",
    "severity": "Gravidade",
    "reason": "Motivo",
    "value": "Valor",
    "suggestion": "Sugestão",
}


@dataclass
class _Simulated:
    plan: MigrationPlan
    df: pd.DataFrame
    connector: Connector
    simulation: Simulation


def _two_columns(rows: list[tuple[str, object]]) -> pd.DataFrame:
    return frame_from_columns(
        {"Item": [r[0] for r in rows], "Detalhe": [r[1] for r in rows]}, pd.RangeIndex(len(rows))
    )


class MigrationPage(QWidget):
    export_requested = Signal(object, str)
    completed = Signal(str, str)
    state_changed = Signal()

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session
        self._latest = LatestTask(session.runner, self)
        self._connector: Connector | None = None
        self._catalog: Catalog | None = None
        self._info: TableInfo | None = None
        self._types: dict[str, tuple[str, str]] = {}
        self._simulated: _Simulated | None = None
        self._filling = False

        self.form = ConnectionForm(session, allow_new=True)
        self.form.changed.connect(self._disconnected)
        self._connect = button("Conectar ao destino", self.connect_destination, primary=True)
        self._status = label(role="muted", wrap=True)
        self.mode = combo(MODES, "create")
        self.mode.setAccessibleName("Modo")
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self._schema = combo([])
        self._schema.setAccessibleName("Schema")
        self._schema.currentIndexChanged.connect(self._schema_changed)
        self.new_table = QLineEdit()
        self.new_table.setPlaceholderText("Nome da nova tabela")
        self.new_table.setAccessibleName("Nome da nova tabela")
        self.new_table.textChanged.connect(self._invalidate)
        self.table = combo([])
        self.table.setAccessibleName("Tabela de destino")
        self.table.currentIndexChanged.connect(self._load_table)
        self._skip = QCheckBox("Gravar só os registros válidos")
        self._keep = QCheckBox("Nulo não apaga o valor existente")
        self._keep.setChecked(True)
        self._transaction = combo(
            {"atomic": "Atômica: tudo ou nada", "batch": "Parcial, por lotes"}
        )
        self._transaction.setAccessibleName("Transação")
        self._batch = Spin()
        self._batch.setRange(1, 100_000)
        self._batch.setValue(1000)
        self._batch.setAccessibleName("Registros por lote")
        for check in (self._skip, self._keep):
            check.toggled.connect(self._invalidate)
        self._transaction.currentIndexChanged.connect(self._invalidate)
        self._batch.valueChanged.connect(self._invalidate)

        side = QWidget()
        left = QVBoxLayout(side)
        left.setContentsMargins(PADDING, PADDING, PADDING, PADDING)
        left.setSpacing(7)
        left.addWidget(label("Destino", "heading"))
        left.addWidget(self.form)
        left.addWidget(self._connect)
        left.addWidget(self._status)
        self._options = QWidget()
        options = QFormLayout(self._options)
        options.setContentsMargins(0, 0, 0, 0)
        options.setVerticalSpacing(6)
        options.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        self._schema_label = label("Schema", "muted")
        options.addRow(label("Modo", "muted"), self.mode)
        options.addRow(self._schema_label, self._schema)
        options.addRow(label("Tabela", "muted"), self.new_table)
        options.addRow(self.table)
        options.addRow(label("Transação", "muted"), self._transaction)
        self._batch_label = label("Registros por lote", "muted")
        options.addRow(self._batch_label, self._batch)
        options.addRow(self._skip)
        options.addRow(self._keep)
        left.addWidget(self._options)
        left.addStretch(1)

        self.mapping = mapping_table(_HEADERS)
        self.mapping.horizontalHeader().setStretchLastSection(True)
        self.mapping.itemChanged.connect(self._item_changed)
        self._summary = SimpleFrameModel(self)
        self._issues = SimpleFrameModel(self)
        self._summary_table = simple_table(self._summary)
        self._issues_table = simple_table(self._issues)
        self._sql = QPlainTextEdit()
        self._sql.setReadOnly(True)
        self._sql.setFont(theme.mono_font())
        self._sql.setAccessibleName("Comandos planejados")
        self._result = SimpleFrameModel(self)
        self._result_table = simple_table(self._result)
        self._tabs = QTabWidget()
        for widget, name in (
            (self._summary_table, "Simulação"),
            (self._issues_table, "Rejeitados"),
            (self._sql, "Comandos"),
            (self._result_table, "Execução"),
        ):
            self._tabs.addTab(widget, name)

        self._hint = label(role="muted", wrap=True)
        self._simulate = button("Simular", self.run_simulation, primary=True)
        self._execute = button("Executar migração…", self.run_migration)
        self._export = button(
            "Exportar rejeitados…",
            lambda: self.export_requested.emit(self._issues.df, "migracao_rejeitados"),
        )
        actions = QHBoxLayout()
        actions.setContentsMargins(4, GAP, 0, 0)
        actions.setSpacing(6)
        actions.addWidget(self._hint, 1)
        actions.addWidget(self._export)
        actions.addWidget(self._simulate)
        actions.addWidget(self._execute)
        right = QWidget()
        body = QVBoxLayout(right)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        vertical = QSplitter(Qt.Orientation.Vertical)
        mapping_area = panel(QWidget())
        mapping_layout = QVBoxLayout(mapping_area)
        mapping_layout.setContentsMargins(8, 8, 8, 8)
        mapping_layout.addWidget(self.mapping)
        vertical.addWidget(mapping_area)
        vertical.addWidget(self._tabs)
        vertical.setSizes([330, 260])
        body.addWidget(vertical, 1)
        body.addLayout(actions)
        splitter = QSplitter()
        splitter.addWidget(scrollable(side, as_panel=True))
        splitter.addWidget(right)
        splitter.setSizes([260, 930])
        splitter.setStretchFactor(1, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)
        self._disconnected()

    # --- estado ---

    @property
    def can_simulate(self) -> bool:
        return self._simulate.isEnabled()

    @property
    def can_execute(self) -> bool:
        return self._execute.isEnabled()

    def _set_status(self, text: str, role: str = "muted") -> None:
        self._status.setText(text)
        self._status.setVisible(bool(text))
        set_role(self._status, role)

    def _invalidate(self) -> None:
        """Qualquer mudança no plano exige simular de novo."""
        if self._filling:
            return
        self._simulated = None
        existing = self.mode.currentData() != "create"
        batch = self._transaction.currentData() == "batch"
        self._batch.setVisible(batch)
        self._batch_label.setVisible(batch)
        self._keep.setVisible(self.mode.currentData() in ("update", "upsert"))
        ready = (
            self._connector is not None
            and self._session.current is not None
            and self.mapping.rowCount() > 0
            and bool(self.table.currentText() if existing else self.new_table.text().strip())
        )
        self._simulate.setEnabled(ready)
        self._execute.setEnabled(False)
        self._highlight_next()
        for table in (self._summary, self._issues, self._result):
            table.set_frame(table.df.iloc[:0])
        self._tabs.setTabText(1, "Rejeitados")
        refit_tabs(self._tabs)
        self._sql.clear()
        self._export.setEnabled(False)
        for row in range(self.mapping.rowCount()):
            self._show_static_state(row)
        if self._session.current is None:
            text = "Importe uma base para migrar."
        elif self._connector is None:
            text = "Conecte ao banco de destino. A conexão de consulta é somente leitura."
        elif not ready:
            text = "Escolha a tabela de destino."
        else:
            text = "Confira o mapeamento e simule. A simulação não grava nada."
        self._hint.setText(text)
        self.state_changed.emit()

    def _highlight_next(self) -> None:
        """Conectar, simular e executar: um passo de cada vez fica em destaque."""
        connected = self._connector is not None
        set_primary(self._connect, not connected)
        set_primary(self._simulate, connected and not self.can_execute)
        set_primary(self._execute, self.can_execute)

    def refresh(self) -> None:
        """Base atual ou seus dados mudaram."""
        self._types = {}
        item = self._session.current
        if item and not self.new_table.text():
            self.new_table.setText(_table_name(item.dataset.name))
        self._rebuild()

    def _disconnected(self) -> None:
        self._connector = self._catalog = self._info = None
        self._latest.stop()
        self._set_status("")
        self._options.setEnabled(False)
        self._schema.hide()
        self._schema_label.hide()
        self.table.clear()
        self._mode_changed()

    # --- destino ---

    def connect_destination(self) -> None:
        try:
            connector = self.form.connector()
        except DatabaseError as error:
            self._set_status(str(error), "error")
            return

        def done(catalog: Catalog) -> None:
            self._connector, self._catalog = connector, catalog
            count = sum(map(len, catalog.tables.values()))
            self._set_status(
                f"Conectado: {catalog.description}. {amount(count, 'tabela', 'tabelas')}.",
                "success",
            )
            self._options.setEnabled(True)
            remote = connector.kind == "postgresql"
            self._schema.setVisible(remote)
            self._schema_label.setVisible(remote)
            self._schema.blockSignals(True)
            self._schema.clear()
            for schema in catalog.tables:
                self._schema.addItem(schema, schema)
            self._schema.setCurrentIndex(max(self._schema.findData("public"), 0))
            self._schema.blockSignals(False)
            self._schema_changed()

        self._latest.request(
            "Conectando",
            lambda _: connector.catalog(),
            done,
            lambda text: self._set_status(text, "error"),
        )

    def _schema_changed(self) -> None:
        self.table.blockSignals(True)
        self.table.clear()
        if self._catalog:
            for name in self._catalog.tables.get(self._schema.currentData() or "", []):
                self.table.addItem(name, name)
        self.table.blockSignals(False)
        self._load_table()

    def _mode_changed(self) -> None:
        create = self.mode.currentData() == "create"
        self.new_table.setVisible(create)
        self.table.setVisible(not create)
        self._load_table()

    def _load_table(self) -> None:
        self._info = None
        name = self.table.currentData()
        if self.mode.currentData() == "create" or not self._connector or not name:
            self._rebuild()
            return
        connector, schema = self._connector, self._schema.currentData() or ""

        def done(info: TableInfo) -> None:
            self._info = info
            self._rebuild()

        self._latest.request(
            "Lendo estrutura",
            lambda _: connector.table(schema, name),
            done,
            lambda text: self._set_status(text, "error"),
        )

    # --- mapeamento ---

    def _rebuild(self) -> None:
        self.mapping.setRowCount(0)
        item = self._session.current
        create = self.mode.currentData() == "create"
        if item is None or self._connector is None or (not create and self._info is None):
            self._invalidate()
            return
        if not self._types:
            df = item.df

            def work(context: TaskContext) -> dict[str, tuple[str, str]]:
                found = {}
                for name in df.columns:
                    context.check()
                    found[name] = (
                        TYPE_LABELS[storage_type(df[name].tolist())],
                        suggest_type(df[name]),
                    )
                return found

            def done(types: dict[str, tuple[str, str]]) -> None:
                self._types = types
                self._fill()

            self._latest.request("Lendo tipos da base", work, done, self._hint.setText)
            return
        self._fill()

    def _fill(self) -> None:
        self._filling = True
        create = self.mode.currentData() == "create"
        names = list(self._types)
        self.mapping.setRowCount(len(names))
        targets = [] if create else [c.name for c in self._info.columns if not c.generated]
        matches = {} if create else {m.source: m for m in suggest_mapping(names, targets)}
        for row, name in enumerate(names):
            kind, sql_type = self._types[name]
            match = matches.get(name)
            use = create or bool(match and match.exact)
            self.mapping.setItem(row, _USE, check_item(use, f"Migrar {name}"))
            is_key = bool(match and match.exact and match.target in self._info.primary_key)
            self.mapping.setItem(row, _KEY, check_item(is_key, f"Usar {name} como chave"))
            self.mapping.setItem(row, _SOURCE, text_item(name))
            self.mapping.setItem(row, _KIND, text_item(kind))
            rule = combo({"direct": RULES["direct"]})
            rule.setAccessibleName(f"Conversão de {name}")
            self.mapping.setCellWidget(row, _RULE, rule)
            if create:
                target: QWidget = QLineEdit(name)
                target.textChanged.connect(self._invalidate)
                types = combo(CREATE_TYPES)
                types.setEditable(True)
                types.setCurrentText(sql_type)
                types.setAccessibleName(f"Tipo de destino de {name}")
                types.currentTextChanged.connect(lambda _, row=row: self._type_changed(row))
                self.mapping.setCellWidget(row, _TYPE, types)
            else:
                target = combo({"": "—"} | {t: t for t in targets}, (match and match.target) or "")
                target.activated.connect(lambda _, row=row: self._target_confirmed(row))
                self.mapping.setItem(row, _TYPE, text_item(""))
            target.setAccessibleName(f"Destino de {name}")
            self.mapping.setCellWidget(row, _TARGET, target)
            self.mapping.setItem(
                row, _NULL, check_item(True, "Aceita nulo") if create else text_item("")
            )
            self.mapping.setItem(row, _STATE, text_item(""))
            self._type_changed(row)
            rule.currentIndexChanged.connect(self._invalidate)
        self.mapping.setColumnHidden(_KEY, self.mode.currentData() == "insert")
        header = self.mapping.horizontalHeader()
        widths = {
            _USE: 42,
            _KEY: 50,
            _SOURCE: 88,
            _KIND: 72,
            _TARGET: 108,
            _TYPE: 110,
            _RULE: 124,
            _NULL: 80,
        }
        # A sobra da janela vai para os nomes, depois de reservar a coluna de compatibilidade.
        spare = self.mapping.viewport().width() - sum(widths.values()) - 180
        for column in (_SOURCE, _TARGET):
            widths[column] += min(max(spare // 2, 0), 120)
        for column, width in widths.items():
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.mapping.setColumnWidth(column, width)
        self._filling = False
        self._invalidate()

    def _target_name(self, row: int) -> str:
        widget = self.mapping.cellWidget(row, _TARGET)
        return widget.text().strip() if isinstance(widget, QLineEdit) else widget.currentData()

    def _type_changed(self, row: int) -> None:
        """Oferece só as conversões que fazem sentido para o tipo de destino."""
        types = self.mapping.cellWidget(row, _TYPE)
        if types is not None:
            logical = parse_declared_type(types.currentText(), sqlite=False).logical
        else:
            column = self._info.column(self._target_name(row)) if self._info else None
            self.mapping.item(row, _TYPE).setText((column.declared or "sem tipo") if column else "")
            self.mapping.item(row, _NULL).setText(
                "" if not column else "sim" if column.nullable else "não"
            )
            logical = column.type.logical if column else "text"
        keys = ["direct"]
        if logical in ("date", "timestamp", "timestamptz"):
            keys += ["date_dmy", "date_mdy"]
        if logical == "timestamptz":
            keys.append("local_zone")
        if logical in ("smallint", "integer", "bigint", "numeric", "real"):
            keys += ["number_br", "number_us"]
        rule = self.mapping.cellWidget(row, _RULE)
        chosen = rule.currentData()
        rule.blockSignals(True)
        rule.clear()
        for key in keys:
            rule.addItem(RULES[key], key)
        rule.setCurrentIndex(max(rule.findData(chosen), 0))
        rule.setEnabled(len(keys) > 1)
        rule.blockSignals(False)
        self._invalidate()

    def _target_confirmed(self, row: int) -> None:
        self._filling = True
        chosen = bool(self._target_name(row))
        self.mapping.item(row, _USE).setCheckState(
            Qt.CheckState.Checked if chosen else Qt.CheckState.Unchecked
        )
        self._filling = False
        self._type_changed(row)

    def _item_changed(self) -> None:
        self._invalidate()

    def _checked(self, row: int, column: int) -> bool:
        return self.mapping.item(row, column).checkState() == Qt.CheckState.Checked

    def _set_state(self, row: int, text: str, color: str) -> None:
        self.mapping.blockSignals(True)
        item = self.mapping.item(row, _STATE)
        item.setText(text)
        item.setToolTip(text)
        item.setForeground(theme.color(color))
        self.mapping.blockSignals(False)

    def _show_static_state(self, row: int) -> None:
        if not self._checked(row, _USE):
            suggested = self.mode.currentData() != "create" and self._target_name(row)
            self._set_state(
                row,
                "△ Sugestão: revise e marque" if suggested else "Não migrada",
                theme.WARNING if suggested else theme.MUTED,
            )
        elif not self._target_name(row):
            self._set_state(row, "▲ Escolha o destino", theme.ERROR)
        else:
            self._set_state(row, "Simule para verificar", theme.MUTED)

    # --- plano ---

    def _plan(self) -> MigrationPlan:
        create = self.mode.currentData() == "create"
        columns, key = [], []
        for row in range(self.mapping.rowCount()):
            if not self._checked(row, _USE):
                continue
            source, target = self.mapping.item(row, _SOURCE).text(), self._target_name(row)
            if not target:
                raise DatabaseError(f"Escolha o destino de “{source}” ou desmarque a coluna.")
            types = self.mapping.cellWidget(row, _TYPE)
            columns.append(
                ColumnMap(
                    source,
                    target,
                    types.currentText() if types else "TEXT",
                    self.mapping.cellWidget(row, _RULE).currentData(),
                    self._checked(row, _NULL) if create else True,
                )
            )
            if self.mode.currentData() != "insert" and self._checked(row, _KEY):
                key.append(target)
        return MigrationPlan(
            schema=self._schema.currentData() or "",
            table=self.new_table.text().strip() if create else self.table.currentData(),
            mode=self.mode.currentData(),
            columns=columns,
            key=key,
            skip_rejected=self._skip.isChecked(),
            atomic=self._transaction.currentData() == "atomic",
            batch_size=self._batch.value(),
            keep_when_null=self._keep.isChecked(),
        )

    def run_simulation(self) -> None:
        self._invalidate()
        connector, df = self._connector, self._session.current.df
        try:
            plan = self._plan()
        except DatabaseError as error:
            self._hint.setText(str(error))
            return

        def work(context: TaskContext) -> Simulation:
            db = connector.open()
            try:
                return simulate(db, df, plan, context)
            finally:
                db.close()

        def done(simulation: Simulation) -> None:
            self._simulated = _Simulated(plan, df, connector, simulation)
            self._show_simulation(plan, simulation)

        self._latest.request("Simulando migração", work, done, self._show_problem)

    def _show_problem(self, text: str) -> None:
        self._hint.setText(text)
        self._summary.set_frame(_two_columns([("▲ Não foi possível simular", text)]))
        self._summary_table.fit_columns()
        self._tabs.setCurrentIndex(0)

    def _show_simulation(self, plan: MigrationPlan, s: Simulation) -> None:
        allowed = s.can_run(plan)
        rows = [("▲ Impedimento", text) for text in s.blockers]
        rows += [
            ("Destino", s.destination),
            ("Tabela", ".".join(filter(None, [s.schema, s.table]))),
            ("Modo", MODES[s.mode]),
            ("Transação", self._transaction.currentText()),
            ("Registros na origem", s.total),
            ("Válidos", s.valid),
            ("A inserir", len(s.inserts)),
            ("A atualizar", len(s.updates)),
            ("Ignorados", len(s.ignored)),
            ("Rejeitados", len(s.rejected)),
        ]
        rows += [("△ Aviso", text) for text in s.warnings]
        rows += [("Conversão", text) for text in s.conversions]
        self._summary.set_frame(_two_columns(rows))
        self._summary_table.fit_columns()
        self._show_issues(s.issues, len(s.rejected))
        self._sql.setPlainText("\n\n".join(s.operations))
        counts = s.issues.groupby("column")["row"].nunique() if len(s.issues) else {}
        blocked = {c.source for c in plan.columns if any(f"“{c.target}”" in b for b in s.blockers)}
        for row in range(self.mapping.rowCount()):
            source = self.mapping.item(row, _SOURCE).text()
            if not self._checked(row, _USE):
                continue
            count = counts.get(source, 0)
            if count or source in blocked:
                text = (
                    f"▲ {amount(count, 'registro rejeitado', 'registros rejeitados')}"
                    if count
                    else "▲ Impedimento"
                )
                self._set_state(row, text, theme.ERROR)
            else:
                self._set_state(row, "✓ Compatível", theme.ACCENT)
        self._tabs.setCurrentIndex(0)
        self._execute.setEnabled(allowed)
        self._highlight_next()
        if s.blockers:
            text = f"{amount(len(s.blockers), 'impedimento', 'impedimentos')}. Corrija-os e simule de novo."
        elif allowed:
            text = f"{amount(s.valid, 'registro pronto', 'registros prontos')}. Nada foi gravado ainda."
        elif s.rejected:
            text = (
                f"{amount(len(s.rejected), 'registro rejeitado', 'registros rejeitados')}. Corrija-os ou marque “Gravar só os "
                "registros válidos” e simule de novo."
            )
        else:
            text = "Nenhum registro a gravar."
        self._hint.setText(text)
        self.state_changed.emit()

    def _show_issues(self, issues: pd.DataFrame | None, count: int) -> None:
        table = issues if issues is not None else empty_issues()
        self._issues.set_frame(table.rename(columns=_ISSUE_NAMES))
        self._issues_table.fit_columns()
        self._tabs.setTabText(1, f"Rejeitados ({count:n})")
        refit_tabs(self._tabs)
        self._export.setEnabled(len(table) > 0)

    # --- execução ---

    def run_migration(self) -> None:
        ready, item = self._simulated, self._session.current
        if not ready or item is None or item.df is not ready.df:
            self._invalidate()
            return
        s, plan = ready.simulation, ready.plan
        parts = []
        if s.inserts:
            parts.append(f"inserir {amount(len(s.inserts), 'registro', 'registros')}")
        if s.updates:
            parts.append(
                f"atualizar {amount(len(s.updates), 'registro existente', 'registros existentes')}"
            )
        details = [f"Destino: {s.destination}", f"Tabela: {s.table}", f"Modo: {MODES[s.mode]}"]
        if s.rejected:
            details.append(
                f"{amount(len(s.rejected), 'registro rejeitado fica de fora', 'registros rejeitados ficam de fora')}."
            )
        details.append(
            "Se algo falhar, tudo é desfeito (ROLLBACK)."
            if plan.atomic
            else "Por lotes: o que já foi confirmado não é desfeito se um lote falhar."
        )
        if not ask(
            self,
            "Executar migração",
            f"Gravar no banco: {' e '.join(parts)}?",
            "Executar migração",
            "\n".join(details),
        ):
            return

        def done(result: MigrationResult) -> None:
            item.migration = (plan, result)
            self._session.modified = True
            self._show_result(result)

        self._session.runner.run(
            "Migrando",
            lambda context: execute(ready.connector.open, ready.df, plan, context),
            done,
            writes=True,
        )

    def _show_result(self, r: MigrationResult) -> None:
        # Repetir exige simular outra vez: o destino mudou.
        self._simulated = None
        self._execute.setEnabled(False)
        self._highlight_next()
        rows = [
            ("Estado final", r.state),
            ("Inseridos", r.inserted),
            ("Atualizados", r.updated),
            ("Ignorados", r.ignored),
            ("Rejeitados", r.rejected),
            ("Confirmados no banco", r.confirmed),
            ("Registros no destino", r.destination_count),
            ("Duração", f"{r.duration:.2f} s"),
        ]
        if r.error:
            rows.insert(1, ("▲ Falha", r.error))
        rows += [("△ Observação", text) for text in r.notes]
        self._result.set_frame(_two_columns(rows))
        self._result_table.fit_columns()
        self._show_issues(r.issues, r.rejected)
        self._tabs.setCurrentIndex(3)
        if r.state == COMMITTED:
            text = f"Migração confirmada: {amount(r.inserted, 'inserido', 'inseridos')} e {amount(r.updated, 'atualizado', 'atualizados')}."
            self.completed.emit(text, "success")
        else:
            text = f"{r.state}. {r.error}"
            self.completed.emit(text, "error")
        self._hint.setText(text)
        self.state_changed.emit()


def _table_name(text: str) -> str:
    return "_".join("".join(c if c.isalnum() else " " for c in text).lower().split())
