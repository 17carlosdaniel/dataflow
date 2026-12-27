"""Janela principal: menus, navegação, painéis e o fluxo entre eles."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pandas as pd
from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QKeySequence,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDockWidget,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QTabWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core.compare import Comparison
from ..core.operations import OPERATIONS
from ..core.pipeline import (
    Preview,
    RecipeError,
    Step,
    check_steps,
    recipe_from_json,
    recipe_to_json,
)
from ..core.project import PROJECT_SUFFIX, ProjectError, load_project, save_project, write_atomic
from ..core.tasks import CancelledError, TaskContext
from ..core.values import amount
from ..io.common import describe_os_error
from ..io.files import FILE_FILTER, KINDS, SQLITE_SUFFIXES, read_file
from ..io.report import comparison_tables, export_report
from ..io.writers import ExportOptions, ExportResult, export_table
from .compare_page import ComparePage
from .connection import Connector, DatabaseDialog, ReconnectDialog
from .data_page import DataPage
from .dialogs import AboutDialog, GuideDialog, ShortcutsDialog, ask, ask_save, confirm_replace
from .export_dialog import ExportDialog, ExportScope, safe_name
from .icons import icon
from .import_dialog import ImportDialog, probe
from .migration_page import MigrationPage
from .operation_panel import OperationPanel
from .preferences import Preferences
from .preview_panel import PreviewPanel
from .quality_page import QualityPage
from .report_page import ReportPage
from .session import IssueIndex, OpenDataset, Session, open_dataset
from .settings_page import ROW_HEIGHTS, SettingsPage
from .side_panels import ColumnPanel, IssuesPanel, StepsPanel
from .start_page import StartPage
from .tasks import KNOWN_ERRORS, TaskIndicator, TaskRunner, show_error
from .theme import GAP
from .widgets import Notice, label

# De cima para baixo, na ordem em que os dados passam pelo programa.
PAGE_GROUPS = [
    ("Entrada", [("data", "Dados", "table")]),
    (
        "Processamento",
        [
            ("quality", "Qualidade", "quality"),
            ("transform", "Transformações", "transform"),
            ("compare", "Comparação", "compare"),
        ],
    ),
    ("Armazenamento", [("migration", "Migração", "database")]),
    ("Saída", [("report", "Relatórios", "report")]),
    ("", [("settings", "Configurações", "settings")]),
]
_DATA_PAGES = ("data", "transform")
_NAV_WIDTH, _NAV_COLLAPSED = 172, 48
_COMPACT_HEIGHT = 640


class Dock(QDockWidget):
    """Fechar pelo X equivale a desmarcar o painel no menu Exibir."""

    def __init__(self, title: str, content: QWidget, action: QAction, parent: QMainWindow) -> None:
        super().__init__(title, parent)
        self.setObjectName(f"dock_{title}")
        self.setWidget(content)
        self.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
        )
        self.action = action

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()
        self.action.setChecked(False)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.preferences = Preferences()
        self.runner = TaskRunner(self)
        self.session = Session(self.runner, self.preferences)
        self._project_path: Path | None = None
        self._queue: list[Path] = []
        self._page = "data"
        self._previewed: tuple[Step | None, str] | None = None
        self.setAcceptDrops(True)
        self._compact = False
        self.setMinimumSize(900, 480)

        self._build_pages()
        self._build_actions()
        self._build_docks()
        self._build_status()
        self._connect()
        self._restore_layout()
        self._apply_preferences("row_height")
        self.show_page("data")
        self._refresh_all()

    # --- montagem ---

    def _build_pages(self) -> None:
        self.start = StartPage(self.preferences)
        self.data = DataPage(self.session)
        self.preview = PreviewPanel()
        self.quality = QualityPage(self.session)
        self.compare = ComparePage(self.session)
        self.migration = MigrationPage(self.session)
        self.report = ReportPage(self.session)
        self.settings = SettingsPage(self.preferences)
        self.stack = QStackedWidget()
        for page in (
            self.start,
            self.data,
            self.preview,
            self.quality,
            self.compare,
            self.migration,
            self.report,
            self.settings,
        ):
            self.stack.addWidget(page)

        self._navigation = QWidget()
        self._navigation.setObjectName("navigation")
        self._navigation.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        column = QVBoxLayout(self._navigation)
        column.setContentsMargins(6, 2, 6, 6)
        column.setSpacing(2)
        self._nav_group = QActionGroup(self)
        self._nav_buttons: list[QToolButton] = []
        self._nav_titles: list[QLabel] = []
        self._nav_gaps: list[QWidget] = []
        for title, pages in PAGE_GROUPS:
            if title:
                caption = label(title, "group")
                gap = QWidget()
                gap.setFixedHeight(10)
                column.addWidget(caption)
                column.addWidget(gap)
                self._nav_titles.append(caption)
                self._nav_gaps.append(gap)
            else:
                column.addStretch()
            for page in pages:
                column.addWidget(self._navigation_button(*page))
        self._collapse = QAction("Recolher navegação", self)
        self._collapse.setCheckable(True)
        self._collapse.setShortcut("Ctrl+B")
        toggle = QToolButton()
        toggle.setObjectName("collapse")
        toggle.setDefaultAction(self._collapse)
        toggle.setIconSize(QSize(18, 18))
        toggle.setSizePolicy(toggle.sizePolicy().Policy.Expanding, toggle.sizePolicy().Policy.Fixed)
        column.addWidget(toggle)
        self._nav_buttons.append(toggle)
        self._collapse.toggled.connect(self._set_navigation_collapsed)

        center = QWidget()
        layout = QHBoxLayout(center)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GAP)
        layout.addWidget(self._navigation)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(center)
        self.setContentsMargins(GAP, 0, GAP, 0)
        self.notice = Notice(self.stack, self.preferences)

    def _navigation_button(self, key: str, text: str, icon_name: str) -> QToolButton:
        number = len(self._nav_buttons) + 1
        action = QAction(icon(icon_name), text, self)
        action.setIconText(f"  {text}")
        action.setCheckable(True)
        action.setData(key)
        action.setShortcut(QKeySequence(f"Ctrl+{number}"))
        action.setToolTip(f"{text} (Ctrl+{number})")
        action.triggered.connect(partial(self.show_page, key))
        self._nav_group.addAction(action)
        self.addAction(action)
        nav = QToolButton()
        nav.setDefaultAction(action)
        nav.setIconSize(QSize(18, 18))
        nav.setSizePolicy(nav.sizePolicy().Policy.Expanding, nav.sizePolicy().Policy.Fixed)
        self._nav_buttons.append(nav)
        return nav

    def _action(
        self,
        text: str,
        slot: Callable[[], object],
        shortcut: Any = None,
        icon_name: str | None = None,
    ) -> QAction:
        action = QAction(text, self)
        if icon_name:
            action.setIcon(icon(icon_name))
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
            keys = action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
            action.setToolTip(f"{text.replace('&', '').rstrip('…')} ({keys})")
        action.triggered.connect(lambda: slot())
        return action

    def _build_actions(self) -> None:
        keys = QKeySequence.StandardKey
        make = self._action
        self.new_action = make("&Novo projeto", self.new_project, keys.New, "new")
        self.open_action = make("&Abrir projeto…", self.choose_project, keys.Open, "folder")
        self.save_action = make("&Salvar projeto", self.save, keys.Save, "save")
        self.save_as_action = make("Salvar projeto &como…", self.save_as, "Ctrl+Shift+S")
        self.import_action = make("&Importar dados…", self.choose_files, "Ctrl+I", "import")
        self.export_action = make("&Exportar dados…", self.export_data, "Ctrl+E", "export")
        self.export_db_action = make(
            "Exportar para &banco de dados", partial(self.show_page, "migration")
        )
        self.quit_action = make("Sai&r", self.close, "Ctrl+Q")
        self.undo_action = make(
            "&Desfazer", partial(self.session.move_history, False), keys.Undo, "undo"
        )
        self.redo_action = make(
            "&Refazer", partial(self.session.move_history, True), "Ctrl+Y", "redo"
        )
        self.redo_action.setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        self.find_action = make("&Localizar", self.find, keys.Find, "search")
        self.replace_action = make(
            "&Substituir…", partial(self.start_operation, "replace_value"), "Ctrl+H"
        )
        self.copy_action = make("&Copiar", self.copy, keys.Copy, "copy")
        self.analyze_action = make("Analisar &qualidade", self.analyze, "F5", "quality")
        self.duplicates_action = make("Identificar &duplicados", self.show_duplicates, "Ctrl+D")
        self.compare_action = make(
            "Comparar &bases", partial(self.show_page, "compare"), None, "compare"
        )
        self.save_recipe_action = make("Salvar receita de etapas…", self.save_recipe)
        self.load_recipe_action = make("Aplicar receita…", self.choose_recipe)
        self.sqlite_action = make(
            "Abrir &SQLite…", partial(self.open_database, "sqlite"), None, "database"
        )
        self.postgres_action = make(
            "Conectar ao &PostgreSQL…", partial(self.open_database, "postgresql")
        )
        self.map_action = make("&Mapear colunas", partial(self.show_page, "migration"))
        self.simulate_action = make("Si&mular migração", self.migration.run_simulation)
        self.execute_action = make("&Executar migração…", self.migration.run_migration)
        self.panel_actions = {
            key: self._action(text, lambda: None)
            for key, text in (
                ("transform", "Painel &Transformar"),
                ("column", "Painel &Coluna"),
                ("steps", "&Etapas aplicadas"),
                ("issues", "&Inconsistências"),
            )
        }
        for action in self.panel_actions.values():
            action.setCheckable(True)
        self.status_action = self._action("&Barra de status", lambda: None)
        self.status_action.setCheckable(True)
        self.status_action.setChecked(True)
        self.guide_action = make(
            "&Documentação", lambda: self._open(GuideDialog(self)), keys.HelpContents
        )
        self.shortcuts_action = make("&Atalhos", self.show_shortcuts)
        self.about_action = make(
            "&Sobre o DataFlow", lambda: self._open(AboutDialog(self.windowIcon(), self))
        )
        self._build_menus()

        bar = QToolBar("Ferramentas")
        bar.setObjectName("toolbar")
        bar.setMovable(False)
        bar.setIconSize(QSize(18, 18))
        bar.addActions([self.new_action, self.open_action, self.save_action])
        bar.addSeparator()
        # Na ordem do fluxo: entra, confere, compara e sai.
        bar.addActions(
            [self.import_action, self.analyze_action, self.compare_action, self.export_action]
        )
        bar.addSeparator()
        bar.addActions([self.undo_action, self.redo_action, self.find_action])
        for action, text in (
            (self.import_action, "Importar"),
            (self.export_action, "Exportar"),
            (self.analyze_action, "Analisar"),
            (self.compare_action, "Comparar"),
        ):
            action.setIconText(f" {text}")
            bar.widgetForAction(action).setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            )
        self.toolbar = bar
        self.addToolBar(bar)

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("&Arquivo")
        file_menu.addActions([self.new_action, self.open_action])
        self._recent_menu = file_menu.addMenu("Projetos &recentes")
        self._recent_menu.aboutToShow.connect(self._fill_recent)
        file_menu.addActions([self.save_action, self.save_as_action])
        file_menu.addSeparator()
        file_menu.addActions([self.import_action, self.export_action, self.export_db_action])
        file_menu.addSeparator()
        file_menu.addAction(self.quit_action)
        edit = bar.addMenu("&Editar")
        edit.addActions([self.undo_action, self.redo_action])
        edit.addSeparator()
        edit.addActions([self.find_action, self.replace_action, self.copy_action])

        data = bar.addMenu("&Dados")
        data.addActions([self.analyze_action, self.duplicates_action])
        data.addSeparator()
        self._operation_menus = []
        for title, categories in (
            ("Tratar campos &vazios", ["Campos vazios"]),
            ("&Padronizar valores", ["Textos", "Dados brasileiros"]),
            ("Alterar &tipos", ["Tipos"]),
            ("&Colunas", ["Colunas"]),
        ):
            menu = data.addMenu(title)
            self._operation_menus.append(menu)
            for category in categories:
                if menu.actions():
                    menu.addSeparator()
                for operation in OPERATIONS.values():
                    if operation.category == category:
                        menu.addAction(
                            f"{operation.label}…", partial(self.start_operation, operation.key)
                        )
        self._validate_action = data.addAction(
            "Validar c&oluna…", partial(self.start_operation, "validate")
        )
        data.addSeparator()
        data.addAction(self.compare_action)
        data.addSeparator()
        data.addActions([self.save_recipe_action, self.load_recipe_action])

        database = bar.addMenu("&Banco de dados")
        database.addActions([self.sqlite_action, self.postgres_action])
        database.addSeparator()
        database.addActions([self.map_action, self.simulate_action, self.execute_action])
        view = bar.addMenu("E&xibir")
        view.addActions(list(self.panel_actions.values()))
        view.addSeparator()
        view.addActions([self._collapse, self.status_action])
        helping = bar.addMenu("Aj&uda")
        helping.addActions([self.guide_action, self.shortcuts_action, self.about_action])

    def _build_docks(self) -> None:
        self.operations = OperationPanel(self.session)
        self.operations.set_selection_source(self.data.table.selected_columns)
        self.column_panel = ColumnPanel(self.session)
        self.steps = StepsPanel(self.session)
        self.issues = IssuesPanel(self.session)
        self.setDockOptions(
            QMainWindow.DockOption.AllowTabbedDocks | QMainWindow.DockOption.AllowNestedDocks
        )
        self.setTabPosition(Qt.DockWidgetArea.RightDockWidgetArea, QTabWidget.TabPosition.North)
        self._docks_sized = False
        self.docks = {
            key: Dock(title, widget, self.panel_actions[key], self)
            for key, title, widget in (
                ("transform", "Transformar", self.operations),
                ("column", "Coluna", self.column_panel),
                ("steps", "Etapas aplicadas", self.steps),
                ("issues", "Inconsistências", self.issues),
            )
        }
        right = Qt.DockWidgetArea.RightDockWidgetArea
        for key in ("transform", "column", "steps"):
            self.addDockWidget(right, self.docks[key])
        # A aba já traz o nome; a barra de título repetida tomaria espaço do formulário.
        for key in ("transform", "column"):
            self.docks[key].setTitleBarWidget(QWidget())
        self.tabifyDockWidget(self.docks["transform"], self.docks["column"])
        self.docks["transform"].raise_()
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.docks["issues"])
        self.setCorner(Qt.Corner.BottomRightCorner, right)

    def _build_status(self) -> None:
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        self._info = label()
        self._issue_button = QPushButton()
        self._issue_button.setObjectName("statusButton")
        self._issue_button.setToolTip("Mostrar ou ocultar a lista de inconsistências")
        self._issue_button.clicked.connect(self.panel_actions["issues"].toggle)
        bar.addWidget(self._info, 1)
        bar.addPermanentWidget(TaskIndicator(self.runner))
        bar.addPermanentWidget(self._issue_button)

    def _connect(self) -> None:
        s = self.session
        s.datasets_changed.connect(self._datasets_changed)
        s.current_changed.connect(self._current_changed)
        s.data_changed.connect(self._data_changed)
        s.quality_changed.connect(self._quality_changed)
        self.runner.started.connect(self._update_actions)
        self.runner.ended.connect(self._update_actions)
        self.runner.cancelled.connect(
            lambda title: self.notice.show_message(
                f"{title}: cancelado. Nada foi alterado.", "muted"
            )
        )

        self.start.open_file.connect(self.choose_files)
        self.start.open_project.connect(self.choose_project)
        self.start.open_database.connect(partial(self.open_database, "sqlite"))
        self.start.recent_chosen.connect(lambda name: self.open_project(Path(name)))

        self.data.message.connect(self.notice.show_message)
        self.data.column_selected.connect(self.column_panel.show_column)
        self.data.view_changed.connect(self._update_info)
        self.data.operation_requested.connect(self._operation_with)
        self.data.close_requested.connect(self.close_dataset)
        self.operations.preview_requested.connect(self._preview_step)
        self.preview.applied.connect(self._apply_preview)
        self.preview.edited.connect(self._edit_previewed)
        self.preview.cancelled.connect(self._cancel_preview)
        self.steps.edit_requested.connect(self._edit_step)
        self.steps.toggle_requested.connect(self._toggle_step)
        self.steps.remove_requested.connect(self._remove_step)
        self.column_panel.type_assigned.connect(self._assign_type)
        self.issues.located.connect(self._locate)

        self.quality.column_opened.connect(lambda name: self._locate(None, name))
        self.quality.record_opened.connect(lambda row: self._locate(row, None))
        self.quality.operation_requested.connect(self._operation_with)
        self.quality.export_requested.connect(self.export_frame)
        self.compare.export_requested.connect(self._export_comparison)
        self.compare.import_requested.connect(self.choose_files)
        self.migration.export_requested.connect(self.export_frame)
        self.migration.completed.connect(self._migration_completed)
        self.migration.state_changed.connect(self._update_actions)
        self.report.export_requested.connect(self._export_report)
        self.settings.changed.connect(self._apply_preferences)
        for action in self.panel_actions.values():
            action.toggled.connect(self._update_docks)
        self.status_action.toggled.connect(self.statusBar().setVisible)

    def _restore_layout(self) -> None:
        area = self.screen().availableGeometry()
        geometry = self.preferences.raw("geometry")
        if not (isinstance(geometry, QByteArray) and self.restoreGeometry(geometry)):
            self.resize(min(1440, area.width() - 40), min(860, area.height() - 60))
        width, height = self.width(), self.height()
        defaults = {"transform": True, "column": True, "steps": True, "issues": height >= 800}
        for key, action in self.panel_actions.items():
            action.setChecked(self.preferences.flag(f"panel_{key}", defaults[key]))
        self._collapse.setChecked(self.preferences.flag("navigation_collapsed", width < 1200))
        self._set_navigation_collapsed(self._collapse.isChecked())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._arrange_docks()

    def _size_docks(self) -> None:
        """O Qt só respeita os tamanhos pedidos quando os painéis já estão visíveis."""
        self.resizeDocks(
            [self.docks["transform"]],
            [250 if self.width() < 1200 else 310],
            Qt.Orientation.Horizontal,
        )
        self.resizeDocks([self.docks["issues"]], [self.height() // 4], Qt.Orientation.Vertical)
        if not self._compact:
            available = self.height() - 140
            self.resizeDocks(
                [self.docks["transform"], self.docks["steps"]],
                [available * 3 // 5, available * 2 // 5],
                Qt.Orientation.Vertical,
            )

    def _arrange_docks(self) -> None:
        """Em janelas baixas as etapas viram aba: dois painéis empilhados não caberiam."""
        compact = self.height() < _COMPACT_HEIGHT
        if compact == self._compact:
            return
        self._compact = compact
        steps, transform = self.docks["steps"], self.docks["transform"]
        if compact:
            steps.setWindowTitle("Etapas")
            steps.setTitleBarWidget(QWidget())
            self.tabifyDockWidget(self.docks["column"], steps)
        else:
            steps.setWindowTitle("Etapas aplicadas")
            steps.setTitleBarWidget(None)
            # splitDockWidget não tira um painel das abas; é preciso soltá-lo antes.
            self.removeDockWidget(steps)
            self.addDockWidget(
                Qt.DockWidgetArea.RightDockWidgetArea, steps, Qt.Orientation.Vertical
            )
        self._docks_sized = False
        self._update_docks()
        transform.raise_()

    # --- navegação e estado ---

    def _set_navigation_collapsed(self, collapsed: bool) -> None:
        self._navigation.setFixedWidth(_NAV_COLLAPSED if collapsed else _NAV_WIDTH)
        style = (
            Qt.ToolButtonStyle.ToolButtonIconOnly
            if collapsed
            else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        for nav in self._nav_buttons:
            nav.setToolButtonStyle(style)
        for title, gap in zip(self._nav_titles, self._nav_gaps, strict=True):
            title.setHidden(collapsed)
            gap.setVisible(collapsed)
        self._collapse.setIcon(icon("expand" if collapsed else "collapse"))
        self._collapse.setText("Expandir navegação" if collapsed else "Recolher navegação")
        self._collapse.setIconText("  Recolher")

    def show_page(self, key: str) -> None:
        self._page = key
        for action in self._nav_group.actions():
            action.setChecked(action.data() == key)
        if key in _DATA_PAGES:
            widget = (
                self.start
                if not self.session.items
                else self.preview
                if self._previewed
                else self.data
            )
        else:
            widget = getattr(self, key)
        if widget is not self.stack.currentWidget():
            self.notice.hide()
        self.stack.setCurrentWidget(widget)
        if key == "transform":
            self.panel_actions["transform"].setChecked(True)
        self._update_docks()
        if key == "transform" and self.session.items:
            self.docks["transform"].raise_()
        self._update_actions()

    def _update_docks(self) -> None:
        shown = self._page in _DATA_PAGES and bool(self.session.items)
        for key, dock in self.docks.items():
            dock.setVisible(shown and self.panel_actions[key].isChecked())
        if shown and not self._docks_sized:
            self._docks_sized = True
            self._size_docks()

    def _update_actions(self) -> None:
        item, busy = self.session.current, self.runner.busy
        for action in (
            self.export_action,
            self.analyze_action,
            self.duplicates_action,
            self.replace_action,
            self.save_recipe_action,
            self.load_recipe_action,
            self._validate_action,
        ):
            action.setEnabled(item is not None)
        self.find_action.setEnabled(item is not None)
        for menu in self._operation_menus:
            menu.setEnabled(item is not None)
        self.save_action.setEnabled(bool(self.session.items))
        self.save_as_action.setEnabled(bool(self.session.items))
        pipeline = item.dataset.pipeline if item else None
        self.undo_action.setEnabled(bool(pipeline and pipeline.can_undo) and not busy)
        self.redo_action.setEnabled(bool(pipeline and pipeline.can_redo) and not busy)
        self.simulate_action.setEnabled(self.migration.can_simulate and not busy)
        self.execute_action.setEnabled(self.migration.can_execute and not busy)
        self._update_info()
        self._update_title()

    def _update_title(self) -> None:
        name = self._project_path.stem if self._project_path else "Projeto não salvo"
        self.setWindowTitle(f"{name}[*] - DataFlow" if self.session.items else "DataFlow[*]")
        self.setWindowModified(self.session.modified and bool(self.session.items))

    def _update_info(self) -> None:
        item = self.session.current
        if item is None:
            self._info.setText("Nenhuma base aberta")
            self._issue_button.hide()
            return
        rows, visible = len(item.df), len(self.data.visible_rows)
        text = f"{amount(rows, 'registro', 'registros')} · {amount(len(item.df.columns), 'coluna', 'colunas')}"
        if visible != rows:
            text = f"{visible:n} de {text} (filtrado)"
        selected = self.data.table.selectionModel().selection()
        count = sum(r.width() * r.height() for r in selected)
        if count > 1:
            text += f" · {amount(count, 'célula selecionada', 'células selecionadas')}"
        self._info.setText(f"{item.dataset.name}: {text}")
        severity = item.issues.table["severity"]
        errors, warnings = int((severity == "erro").sum()), int((severity == "aviso").sum())
        self._issue_button.setText(
            f"▲ {amount(errors, 'erro', 'erros')}   △ {amount(warnings, 'aviso', 'avisos')}"
        )
        self._issue_button.show()

    def _refresh_all(self) -> None:
        self._datasets_changed()
        self._current_changed()

    def _datasets_changed(self) -> None:
        self.compare.refresh()
        self.start.refresh()

    def _current_changed(self) -> None:
        self._previewed = None
        self.preview.clear()
        self.data.show_dataset()
        self.operations.reset()
        self._refresh_panels()
        if self._page in _DATA_PAGES:
            self.show_page(self._page)
        self.session.auto_analyze()

    def _data_changed(self) -> None:
        self._previewed = None
        self.preview.clear()
        self.data.refresh_data()
        self.compare.refresh()
        self._refresh_panels()
        if self._page in _DATA_PAGES:
            self.show_page(self._page)

    def _refresh_panels(self) -> None:
        self.steps.refresh()
        self.issues.refresh()
        self.quality.refresh()
        self.quality.duplicates.reset()
        self.migration.refresh()
        self.report.refresh()
        self.column_panel.show_column(self.data.current_column)
        self._update_actions()

    def _quality_changed(self) -> None:
        self.data.refresh_quality()
        self.issues.refresh()
        self.quality.refresh()
        self.report.refresh()
        self.column_panel.show_column(self.data.current_column)
        self._update_info()

    def _apply_preferences(self, name: str) -> None:
        if name == "row_height":
            height = ROW_HEIGHTS.get(self.preferences.text("row_height", "normal"), 25)
            self.data.table.set_row_height(height)
        elif name in ("recent", "remember_recent"):
            self.start.refresh()
        elif name == "null_markers":
            self.session.auto_analyze_again()

    # --- etapas ---

    def start_operation(self, operation: str) -> None:
        self._operation_with(operation, {})

    def _operation_with(self, operation: str, values: dict) -> None:
        if self.session.current is None:
            return
        self._previewed = None
        self.show_page("transform")
        self.operations.start(operation, **values)

    def _edit_step(self, step: Step, number: int) -> None:
        self._previewed = None
        self.show_page("transform")
        self.operations.edit(step, number)

    def _preview_step(self, step: Step, replaced: str | None) -> None:
        pipeline = self.session.current.dataset.pipeline
        steps = pipeline.with_replaced(replaced, step) if replaced else pipeline.with_step(step)
        problems = check_steps(list(pipeline.original.columns), steps)
        own = next((p for p in problems if p.step is step), None)
        if own:
            self.operations.show_problem(own.reason)
            return
        verb = "Mudar esta etapa" if replaced else "Adicionar esta etapa"
        steps = self._resolve_dependents(steps, verb)
        if steps is not None:
            self._request_preview(steps, step, step.title)

    def _resolve_dependents(
        self, steps: list[Step], action: str, disable: bool = False
    ) -> list[Step] | None:
        """Explica quais etapas deixariam de funcionar e pergunta se podem sair junto."""
        columns = list(self.session.current.dataset.original.columns)
        broken = []
        while problems := check_steps(columns, steps):
            broken += problems
            stopped = {p.step.uid for p in problems}
            if disable:
                steps = [
                    Step(s.operation, s.params, False, s.uid) if s.uid in stopped else s
                    for s in steps
                ]
            else:
                steps = [s for s in steps if s.uid not in stopped]
        if not broken:
            return steps
        details = "\n".join(f"• {p.step.title}: {p.reason}" for p in broken[:8])
        if len(broken) > 8:
            details += f"\n… e mais {len(broken) - 8}"
        what = "Desativar também" if disable else "Remover também"
        accepted = ask(
            self,
            "Etapas dependentes",
            f"{action} impede {amount(len(broken), 'etapa', 'etapas')} de funcionar.",
            f"{what} e ver prévia",
            details,
        )
        return steps if accepted else None

    def _remove_step(self, step: Step) -> None:
        steps = self._resolve_dependents(
            self.session.current.dataset.pipeline.without(step.uid), "Remover esta etapa"
        )
        if steps is not None:
            self._request_preview(steps, None, f"Remover a etapa “{step.title}”")

    def _toggle_step(self, step: Step) -> None:
        verb = "Desativar" if step.enabled else "Ativar"
        steps = self._resolve_dependents(
            self.session.current.dataset.pipeline.with_toggled(step.uid), f"{verb} esta etapa", True
        )
        if steps is not None:
            self._request_preview(steps, None, f"{verb} a etapa “{step.title}”")

    def _request_preview(self, steps: list[Step], step: Step | None, title: str) -> None:
        item = self.session.current

        def done(preview: Preview, issues: IssueIndex) -> None:
            if item is not self.session.current:
                return
            self._previewed = (step, title)
            self.preview.show_preview(preview, issues, title, item.df)
            self.show_page("transform")

        failed = self.operations.show_problem if step else None
        if not self.session.preview(steps, step.uid if step else None, done, failed):
            self.notice.show_message("Aguarde a tarefa em andamento e tente de novo.", "warning")

    def _apply_preview(self, preview: Preview, issues: IssueIndex) -> None:
        title = self._previewed[1]
        self.session.commit(preview, issues)
        self.operations.reset()
        kept = preview.issues["row"].nunique()
        text = f"Aplicado: {title}. {amount(len(preview.changes), 'valor alterado', 'valores alterados')}."
        if len(preview.removed):
            text += f" {amount(len(preview.removed), 'registro removido', 'registros removidos')}."
        if kept:
            text += f" {amount(kept, 'registro com problema mantido como estava', 'registros com problema mantidos como estavam')}."
        self.notice.show_message(text)

    def _edit_previewed(self) -> None:
        self._previewed = None
        self.show_page("transform")

    def _cancel_preview(self) -> None:
        self._previewed = None
        self.preview.clear()
        self.operations.reset()
        self.show_page("transform")

    def _assign_type(self, column: str, kind: str | None) -> None:
        assigned = self.session.current.dataset.assigned_types
        if kind:
            assigned[column] = kind
        else:
            assigned.pop(column, None)
        self.session.modified = True
        self.session.analyze()
        self._update_title()

    def save_recipe(self) -> None:
        item = self.session.current
        steps = item.dataset.pipeline.steps
        if not steps:
            self.notice.show_message("Não há etapas aplicadas para salvar.", "warning")
            return
        path = self._save_name(
            "Salvar receita", f"{safe_name(item.dataset.name)}_receita.json", "Receita (*.json)"
        )
        if not path:
            return
        text, skipped = recipe_to_json(item.dataset.name, steps)
        try:
            write_atomic(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))
        except OSError as error:
            show_error(self, "Salvar receita", describe_os_error(error, path))
            return
        message = (
            f"Receita salva em {path.name}: {amount(len(steps) - len(skipped), 'etapa', 'etapas')}."
        )
        if skipped:
            message += f" {amount(len(skipped), 'correção manual ficou de fora por ser desta base', 'correções manuais ficaram de fora por serem desta base')}."
        self.notice.show_message(message)

    def choose_recipe(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "Aplicar receita", "", "Receita (*.json)")
        if name:
            self.apply_recipe(Path(name))

    def apply_recipe(self, path: Path) -> None:
        try:
            title, added = recipe_from_json(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, RecipeError) as error:
            text = describe_os_error(error, path) if isinstance(error, OSError) else str(error)
            show_error(self, "Aplicar receita", text)
            return
        pipeline = self.session.current.dataset.pipeline
        steps = self._resolve_dependents(
            [*pipeline.steps, *added], "Nesta base, a falta de colunas"
        )
        if steps is None:
            return
        if len(steps) == len(pipeline.steps):
            self.notice.show_message("Nenhuma etapa da receita serve para esta base.", "warning")
            return
        self._request_preview(steps, None, f"Receita “{title or path.stem}”")

    # --- comandos da tela ---

    def find(self) -> None:
        self._previewed = None
        self.show_page("data")
        self.data.search.setFocus()
        self.data.search.selectAll()

    def copy(self) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, QLineEdit):
            focus.copy()
        elif hasattr(focus, "copy_selection"):
            problem = focus.copy_selection()
            if problem:
                self.notice.show_message(problem, "warning")
        elif hasattr(focus, "copy"):
            focus.copy()

    def analyze(self) -> None:
        self.show_page("quality")
        self.session.analyze()

    def show_duplicates(self) -> None:
        self.show_page("quality")
        self.quality.tabs.setCurrentWidget(self.quality.duplicates)

    def _locate(self, row: object, column: str | None) -> None:
        self._previewed = None
        self.show_page("data")
        item = self.session.current
        if row is None and len(item.df):
            row = item.df.index[0]
        self.data.locate(row, column)

    def show_shortcuts(self) -> None:
        shown = [a for a in self.findChildren(QAction) if not a.shortcut().isEmpty()]
        self._open(ShortcutsDialog(shown, self))

    def _open(self, dialog: QDialog) -> None:
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    # --- importação ---

    def choose_files(self) -> None:
        names, _ = QFileDialog.getOpenFileNames(self, "Importar dados", "", FILE_FILTER)
        self.open_paths([Path(name) for name in names])

    def open_paths(self, paths: list[Path]) -> None:
        """Arquivos escolhidos, arrastados ou recebidos na linha de comando."""
        unknown = []
        for path in paths:
            suffix = path.suffix.lower()
            if suffix == PROJECT_SUFFIX:
                self.open_project(path)
                return
            if suffix in KINDS or suffix in SQLITE_SUFFIXES:
                self._queue.append(path)
            else:
                unknown.append(path.name)
        if unknown:
            show_error(
                self, "Formato não suportado", "Não é possível importar: " + ", ".join(unknown[:5])
            )
        self._next_import()

    def _next_import(self) -> None:
        if not self._queue:
            return
        if self.runner.busy:
            self.notice.show_message("Aguarde a tarefa em andamento para importar.", "warning")
            self._queue.clear()
            return
        path = self._queue.pop(0)
        if path.suffix.lower() in SQLITE_SUFFIXES:
            self.open_database("sqlite", path)
            return

        def failed(message: str) -> None:
            show_error(self, f"Importar {path.name}", message)
            self._next_import()

        self.runner.run(
            "Identificando o arquivo",
            lambda _: probe(path),
            lambda found: self._show_import(ImportDialog(self.session, found, self)),
            failed,
        )

    def _show_import(self, dialog: ImportDialog | DatabaseDialog) -> None:
        dialog.imported.connect(self._imported)
        dialog.finished.connect(lambda _: self._next_import())
        self._open(dialog)

    def open_database(self, kind: str, path: Path | None = None) -> None:
        dialog = DatabaseDialog(self.session, self, kind, path)
        self._show_import(dialog)
        if path:
            dialog.connect_database()

    def _imported(self, items: list[OpenDataset]) -> None:
        for item in items:
            self.session.add(item)
        self.show_page("data")
        rejected = sum(len(item.dataset.rejected) for item in items)
        rows = sum(len(item.dataset.original) for item in items)
        text = f"{amount(rows, 'registro importado', 'registros importados')}."
        if rejected:
            text += f" {amount(rejected, 'linha rejeitada', 'linhas rejeitadas')}: veja número e motivo em Etapas aplicadas."
        self.notice.show_message(text, "warning" if rejected else "success")

    def _migration_completed(self, text: str, role: str) -> None:
        if self._page != "migration":
            self.notice.show_message(text, role)

    def close_dataset(self, item: OpenDataset) -> None:
        if self.runner.busy:
            self.notice.show_message("Aguarde a tarefa em andamento.", "warning")
            return
        steps = len(item.dataset.pipeline.steps)
        if steps and not ask(
            self,
            "Fechar base",
            f"Fechar “{item.dataset.name}” e descartar {amount(steps, 'etapa aplicada', 'etapas aplicadas')}?",
            "Fechar base",
            "O arquivo de origem não é alterado.",
        ):
            return
        self.session.remove(item)

    # --- exportação ---

    def _save_name(self, title: str, suggestion: str, pattern: str) -> Path | None:
        folder = self.session.current.dataset.source_path if self.session.current else None
        start = folder.parent if folder and folder.parent.is_dir() else Path.home()
        name, _ = QFileDialog.getSaveFileName(self, title, str(start / suggestion), pattern)
        return Path(name) if name else None

    def export_data(self) -> None:
        item = self.session.current
        scope = ExportScope(
            self.data.visible_rows, self.data.table.selected_row_ids(), self.data.is_filtered
        )
        dialog = ExportDialog(self.session, item, scope, self)
        dialog.confirmed.connect(self._run_export)
        self._open(dialog)

    def _run_export(self, work: Callable[[TaskContext], ExportResult]) -> None:
        def done(result: ExportResult) -> None:
            text = f"{amount(result.rows, 'registro gravado em', 'registros gravados em')} {result.path.name}."
            self.notice.show_message(" ".join([text, *result.notes]))

        if not self.runner.run("Exportando", work, done, writes=True):
            self.notice.show_message("Aguarde a tarefa em andamento e exporte de novo.", "warning")

    def export_frame(self, frame: pd.DataFrame, name: str) -> None:
        path = self._save_name(
            "Exportar lista", f"{name}.xlsx", "Excel (*.xlsx);;CSV (*.csv);;JSON (*.json)"
        )
        if path:
            sources = self.session.source_paths
            self._run_export(
                lambda context: export_table(frame, path, ExportOptions(), sources, context, name)
            )

    def _export_sheets(self, sheets: Callable[[], dict], name: str, main_sheet: str) -> None:
        path = self._save_name(
            "Exportar relatório",
            f"{name}.xlsx",
            "Excel, todas as tabelas (*.xlsx);;JSON, todas as tabelas (*.json);;"
            f"CSV, só {main_sheet} (*.csv)",
        )
        if path:
            sources = self.session.source_paths
            self._run_export(
                lambda context: export_report(sheets(), path, main_sheet, sources, context)
            )

    def _export_comparison(self, comparison: Comparison) -> None:
        policy = self.preferences.text("report_policy", "mask")
        if policy != "full" and ask(
            self,
            "Valores no relatório",
            "Incluir as chaves e os valores completos no relatório de comparação?",
            "Incluir valores",
            "Ao cancelar, os valores saem mascarados ou omitidos, conforme "
            "Configurações > Privacidade.",
        ):
            policy = "full"
        self._export_sheets(
            lambda: comparison_tables(comparison, policy), "comparacao", "Diferenças"
        )

    def _export_report(self, sheets: dict[str, pd.DataFrame]) -> None:
        name = safe_name(self.session.current.dataset.name)
        self._export_sheets(lambda: sheets, f"{name}_relatorio", "Inconsistências")

    # --- projeto ---

    def _fill_recent(self) -> None:
        self._recent_menu.clear()
        for name in self.preferences.recent:
            self._recent_menu.addAction(name, partial(self.open_project, Path(name)))
        if not self._recent_menu.actions():
            self._recent_menu.addAction("Nenhum projeto recente").setEnabled(False)

    def _may_discard(self) -> bool:
        if not (self.session.modified and self.session.items):
            return True
        choice = ask_save(self)
        return self.save() if choice == "save" else choice == "discard"

    def new_project(self) -> None:
        if self._may_discard() and self._stop_task():
            self._project_path = None
            self.session.clear()
            self.show_page("data")

    def choose_project(self) -> None:
        name, _ = QFileDialog.getOpenFileName(
            self, "Abrir projeto", "", f"Projeto do DataFlow (*{PROJECT_SUFFIX})"
        )
        if name:
            self.open_project(Path(name))

    def open_project(self, path: Path) -> None:
        try:
            entries = load_project(path)
        except (OSError, ProjectError) as error:
            text = describe_os_error(error, path) if isinstance(error, OSError) else str(error)
            show_error(self, "Abrir projeto", text)
            return
        if not (self._may_discard() and self._stop_task()):
            return
        jobs, skipped = [], []
        for entry in entries:
            read = self._source_reader(entry)
            if read:
                jobs.append((entry, read))
            else:
                skipped.append(f"{entry['name']}: origem não informada")

        def work(context: TaskContext) -> tuple[list[OpenDataset], list[str]]:
            opened, failures = [], list(skipped)
            for entry, read in jobs:
                try:
                    data = read(context)
                    data.name = entry["name"]
                    opened.append(
                        open_dataset(data, entry["steps"], entry["assigned_types"], context)
                    )
                except CancelledError:
                    raise
                except KNOWN_ERRORS as error:
                    failures.append(f"{entry['name']}: {error}")
            return opened, failures

        def done(found: tuple[list[OpenDataset], list[str]]) -> None:
            opened, failures = found
            self.session.clear()
            for item in opened:
                self.session.add(item)
            # Com bases faltando, salvar no mesmo arquivo as apagaria do projeto.
            self._project_path = None if failures else path
            self.session.modified = bool(failures)
            self.preferences.add_recent(str(path))
            self.start.refresh()
            self.show_page("data")
            if failures:
                show_error(
                    self,
                    "Projeto aberto em parte",
                    "Não foi possível abrir:\n"
                    + "\n".join(failures)
                    + "\n\nO arquivo de projeto não foi alterado.",
                )

        self.runner.run("Abrindo projeto", work, done)

    def _source_reader(self, entry: dict[str, Any]) -> Callable[[TaskContext], Any] | None:
        """Como reler a origem, perguntando o que o projeto não guarda (local novo ou conexão)."""
        source = entry["source"]
        kind = source.get("kind")
        if kind == "postgresql":
            dialog = ReconnectDialog(self.session, entry["name"], source, self)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            connector = dialog.connector
            dialog.deleteLater()
            if not accepted:
                return None
        else:
            path = Path(str(source.get("path", "")))
            if not path.is_file():
                name, _ = QFileDialog.getOpenFileName(
                    self, f"Localizar a origem de “{entry['name']}” ({path.name})"
                )
                if not name:
                    return None
                source = {**source, "path": name}
            if kind != "sqlite":
                return lambda context: read_file(source, None, context)
            connector = Connector("sqlite", Path(source["path"]))
        schema, table = str(source.get("schema", "")), str(source.get("table", ""))
        return lambda context: connector.read(schema, table, None, context)

    def save(self) -> bool:
        return self._save_to(self._project_path) if self._project_path else self.save_as()

    def save_as(self) -> bool:
        current = self._project_path.name if self._project_path else f"projeto{PROJECT_SUFFIX}"
        path = self._save_name(
            "Salvar projeto", current, f"Projeto do DataFlow (*{PROJECT_SUFFIX})"
        )
        if not path:
            return False
        if path.suffix.lower() != PROJECT_SUFFIX:
            path = path.with_name(path.name + PROJECT_SUFFIX)
            if path.exists() and not confirm_replace(self, path):
                return False
        return self._save_to(path)

    def _save_to(self, path: Path) -> bool:
        try:
            save_project(path, [item.dataset for item in self.session.items])
        except OSError as error:
            show_error(self, "Salvar projeto", describe_os_error(error, path))
            return False
        self._project_path = path
        self.session.modified = False
        self.preferences.add_recent(str(path))
        self._update_title()
        self.notice.show_message(
            f"Projeto salvo em {path.name}. Guarda etapas e caminhos, não os dados."
        )
        return True

    # --- janela ---

    def _stop_task(self) -> bool:
        if not self.runner.busy:
            return True
        if not ask(
            self,
            "Tarefa em andamento",
            "Cancelar a tarefa em andamento?",
            "Cancelar tarefa",
            "Uma migração atômica em curso é desfeita (ROLLBACK).",
        ):
            return False
        self.runner.shutdown()
        QApplication.processEvents()
        return True

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() and all(u.isLocalFile() for u in event.mimeData().urls()):
            event.acceptProposedAction()
            self.start.set_drop_active(True)

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self.start.set_drop_active(False)

    def dropEvent(self, event: QDropEvent) -> None:
        self.start.set_drop_active(False)
        event.acceptProposedAction()
        self.open_paths([Path(url.toLocalFile()) for url in event.mimeData().urls()])

    def closeEvent(self, event: QCloseEvent) -> None:
        if not (self._may_discard() and self._stop_task()):
            event.ignore()
            return
        self.preferences.set("geometry", self.saveGeometry())
        self.preferences.set("navigation_collapsed", self._collapse.isChecked())
        for key, action in self.panel_actions.items():
            self.preferences.set(f"panel_{key}", action.isChecked())
        event.accept()
