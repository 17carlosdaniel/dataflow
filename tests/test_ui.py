"""Fluxos da interface com a janela real, sem exibi-la e sem tocar nas preferências do usuário."""

import hashlib
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtWidgets import QApplication, QCheckBox

from dataflow.__main__ import create_app
from dataflow.core.pipeline import make_step
from dataflow.core.project import load_project
from dataflow.io.common import FileError
from dataflow.ui import main_window as main_module
from dataflow.ui import migration_page as migration_module
from dataflow.ui import tasks as tasks_module
from dataflow.ui import theme, widgets
from dataflow.ui.main_window import MainWindow
from dataflow.ui.table import FLAGS_ROLE

EXAMPLES = Path(__file__).parent.parent / "examples"


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or create_app(["teste"])


def wait_until(condition, seconds=15):
    limit = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < limit, "tempo esgotado"
        QApplication.processEvents()
        time.sleep(0.002)


def settle(window):
    """Processa eventos até não restar tarefa, inclusive as que uma tarefa dispara ao acabar."""
    quiet = 0
    while quiet < 5:
        wait_until(lambda: not window.runner.busy)
        QApplication.processEvents()
        quiet = 0 if window.runner.busy else quiet + 1


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    QSettings.setPath(
        QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path / "config")
    )
    failures, dialogs, errors = [], [], []
    monkeypatch.setattr(sys, "excepthook", lambda *found: failures.append(found))
    monkeypatch.setattr(main_module, "ask", lambda *a, **k: True)
    monkeypatch.setattr(migration_module, "ask", lambda *a, **k: True)
    for module in (main_module, tasks_module):
        monkeypatch.setattr(module, "show_error", lambda *a: errors.append(a[2]))
    monkeypatch.setattr(
        MainWindow, "_open", lambda self, dialog: (dialogs.append(dialog), dialog.show())
    )
    window = MainWindow()
    window.dialogs, window.errors = dialogs, errors
    window.resize(1366, 768)
    window.show()
    yield window
    settle(window)
    window.session.modified = False
    window.close()
    window.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert failures == []


@pytest.fixture
def files(tmp_path):
    folder = tmp_path / "dados"
    folder.mkdir()
    return [Path(shutil.copy(EXAMPLES / f"clientes_{n}.csv", folder)) for n in "ab"]


def import_file(window, path):
    window.open_paths([path])
    settle(window)
    dialog = window.dialogs[-1]
    dialog.start_import()
    settle(window)
    return dialog


def preview(window, operation, replaced=None, **values):
    window._preview_step(make_step(operation, **values), replaced)
    settle(window)


def apply(window, operation, **values):
    preview(window, operation, **values)
    window.preview._confirm()
    settle(window)


def column(window, name):
    return window.session.current.df[name].tolist()


# --- tema e tarefas ---


def contrast(foreground: str, background: str) -> float:
    """Razão de contraste WCAG 2.x."""

    def luminance(color: str) -> float:
        channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_text_colors_have_enough_contrast():
    pairs = [
        (text, background)
        for text in (theme.TEXT, theme.MUTED, theme.ERROR, theme.WARNING, theme.ACCENT)
        for background in (
            theme.BACKGROUND,
            theme.SURFACE,
            theme.STRIPE,
            theme.ELEVATED,
            theme.FIELD,
        )
    ]
    pairs += [(theme.ON_PRIMARY, theme.PRIMARY), (theme.TEXT, theme.SELECTION)]
    pairs += [(theme.TEXT, theme.ERROR_TINT), (theme.TEXT, theme.WARNING_TINT)]
    assert [(p, round(contrast(*p), 2)) for p in pairs if contrast(*p) < 4.5] == []


def test_work_runs_outside_the_interface_thread_and_answers_inside_it(window):
    threads = []
    window.runner.run(
        "t",
        lambda _: threads.append(threading.current_thread()),
        lambda _: threads.append(threading.current_thread()),
    )
    assert not window.runner.run("outra", lambda _: None, lambda _: None)
    settle(window)
    assert threads[0] is not threading.main_thread()
    assert threads[1] is threading.main_thread()


def test_cancelling_discards_the_result(window):
    done, cancelled, started = [], [], threading.Event()

    def work(context):
        started.set()
        for _ in range(5000):
            context.check()
            time.sleep(0.001)

    window.runner.cancelled.connect(cancelled.append)
    window.runner.run("Teste", work, done.append)
    assert started.wait(5)
    window.runner.cancel()
    settle(window)
    assert (done, cancelled) == ([], ["Teste"])


def test_unexpected_errors_do_not_show_data(window):
    def leak(_):
        raise ValueError("cpf 529.982.247-25")

    def known(_):
        raise FileError("O arquivo sumiu.")

    window.runner.run("Teste", leak, lambda _: None)
    settle(window)
    window.runner.run("Teste", known, lambda _: None)
    settle(window)
    assert "529" not in window.errors[0]
    assert "ValueError" in window.errors[0]
    assert window.errors[1] == "O arquivo sumiu."


# --- importação, etapas e histórico ---


def test_import_opens_the_table_and_keeps_text(window, files):
    dialog = import_file(window, files[0])
    assert not dialog.isVisible()
    assert column(window, "codigo")[0] == "000001"
    assert window.data.model.rowCount() == 43
    assert window.session.current.quality is not None
    assert "43 registros" in window._info.text()


def test_import_choices_become_columns_and_visible_steps(window, files):
    window.open_paths([files[0]])
    settle(window)
    dialog = window.dialogs[-1]
    names = [dialog._columns.item(r, 1).text() for r in range(dialog._columns.rowCount())]
    dialog._columns.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    kind = dialog._columns.cellWidget(names.index("cadastro"), 2)
    kind.setCurrentIndex(kind.findData("date_dmy"))
    dialog.start_import()
    settle(window)
    item = window.session.current
    assert list(item.df.columns) == names[1:]
    assert [s.operation for s in item.dataset.pipeline.steps] == ["convert_dates"]
    assert item.dataset.original.loc[2, "cadastro"] == "14/02/2018"
    assert item.df.loc[2, "cadastro"].isoformat() == "2018-02-14"


def test_preview_changes_nothing_until_applied(window, files):
    import_file(window, files[0])
    before = column(window, "nome")
    preview(window, "collapse_spaces", columns=["nome"])
    assert window.stack.currentWidget() is window.preview
    assert column(window, "nome") == before
    promised = window.preview._preview.result.df
    window.preview._confirm()
    settle(window)
    assert window.session.current.df is promised
    assert column(window, "nome") != before

    window.undo_action.trigger()
    settle(window)
    assert column(window, "nome") == before
    window.redo_action.trigger()
    settle(window)
    assert column(window, "nome") == promised["nome"].tolist()


def test_cancelled_preview_leaves_no_step(window, files):
    import_file(window, files[0])
    preview(window, "change_case", columns=["nome"], mode="upper")
    window.preview.cancelled.emit()
    assert window.session.current.dataset.pipeline.steps == []
    assert window.stack.currentWidget() is window.data


def test_removing_a_step_takes_its_dependents_after_confirmation(window, files, monkeypatch):
    import_file(window, files[0])
    apply(window, "rename_column", column="nome", new_name="cliente")
    apply(window, "collapse_spaces", columns=["cliente"])
    first = window.session.current.dataset.pipeline.steps[0]

    asked = []
    monkeypatch.setattr(main_module, "ask", lambda *a, **k: asked.append(a) and False)
    window._remove_step(first)
    settle(window)
    assert len(asked) == 1
    assert len(window.session.current.dataset.pipeline.steps) == 2

    monkeypatch.setattr(main_module, "ask", lambda *a, **k: True)
    window._remove_step(first)
    settle(window)
    window.preview._confirm()
    settle(window)
    assert window.session.current.dataset.pipeline.steps == []
    assert "nome" in window.session.current.df.columns


def test_cells_are_flagged_and_located(window, files):
    import_file(window, files[0])
    table = window.session.current.issues.table
    wrong = table[(table["column"] == "cpf") & (table["severity"] == "erro")].iloc[0]
    window._locate(wrong["row"], "cpf")
    index = window.data.table.currentIndex()
    assert window.data.model.row_id(index.row()) == wrong["row"]
    assert index.data(FLAGS_ROLE)
    assert "Erro:" in index.data(Qt.ItemDataRole.ToolTipRole)


def test_search_and_special_filters(window, files):
    import_file(window, files[0])
    window.data.search.setText("silva")
    wait_until(lambda: window.data.is_filtered and len(window.data.visible_rows) < 43)
    assert "filtrado" in window._info.text()
    window.data.search.clear()
    wait_until(lambda: len(window.data.visible_rows) == 43)
    window.data._show.setCurrentIndex(window.data._show.findData("duplicates"))
    assert len(window.data.visible_rows) == 4


def test_every_menu_operation_opens_its_form(window, files):
    import_file(window, files[0])
    opened = 0
    for menu in window._operation_menus:
        for action in menu.actions():
            if not action.isSeparator():
                action.trigger()
                assert window.operations._form is not None
                window.operations._form.values()
                opened += 1
    assert opened > 20


def test_low_windows_turn_the_steps_into_a_tab(window, files):
    import_file(window, files[0])
    steps, transform = window.docks["steps"], window.docks["transform"]
    assert steps not in window.tabifiedDockWidgets(transform)
    window.resize(960, 500)
    QApplication.processEvents()
    assert steps in window.tabifiedDockWidgets(transform)
    window.resize(1366, 768)
    QApplication.processEvents()
    assert steps not in window.tabifiedDockWidgets(transform)


# --- comparação, migração, relatório e projeto ---


def test_compare_two_open_files(window, files):
    for path in files:
        import_file(window, path)
    window.show_page("compare")
    page = window.compare
    page._base_a.setCurrentIndex(0)
    page._base_b.setCurrentIndex(1)
    page._rebuild_mapping()
    for row in range(page._mapping.rowCount()):
        chosen = page._mapping.item(row, 2).text() == "codigo"
        state = Qt.CheckState.Checked if chosen else Qt.CheckState.Unchecked
        page._mapping.item(row, 1).setCheckState(state)
    page.run()
    settle(window)
    assert page._result is not None
    assert page._records.rowCount() > 0


def test_compare_messages_name_the_column_to_mark(window, files):
    for path in files:
        import_file(window, path)
    page = window.compare
    page._base_a.setCurrentIndex(0)
    page._base_b.setCurrentIndex(1)
    page._rebuild_mapping()
    table = page._mapping
    use, key = 0, 1
    for row in range(table.rowCount()):
        for column in (use, key):
            table.item(row, column).setCheckState(Qt.CheckState.Unchecked)
    page.run()
    assert f"“{table.horizontalHeaderItem(key).text()}”" in page._message.text()
    table.item(0, key).setCheckState(Qt.CheckState.Checked)
    page.run()
    assert f"“{table.horizontalHeaderItem(use).text()}”" in page._message.text()
    assert page._result is None


def test_migration_needs_a_new_simulation_after_any_change(window, files, tmp_path):
    import_file(window, files[0])
    window.show_page("migration")
    page, target = window.migration, tmp_path / "destino.db"
    page.form.path.setText(str(target))
    page.connect_destination()
    settle(window)
    assert not page.can_execute
    page.run_simulation()
    settle(window)
    assert page.can_execute
    assert not target.exists()

    page.new_table.setText("outra")
    assert not page.can_execute
    page.run_simulation()
    settle(window)
    page.run_migration()
    settle(window)
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT count(*), min(codigo) FROM outra").fetchone() == (43, "000001")
    db.close()
    assert not page.can_execute


def test_changing_the_data_invalidates_the_simulation(window, files, tmp_path):
    import_file(window, files[0])
    page = window.migration
    page.form.path.setText(str(tmp_path / "destino.db"))
    page.connect_destination()
    settle(window)
    page.run_simulation()
    settle(window)
    assert page.can_execute
    apply(window, "collapse_spaces", columns=["nome"])
    assert not page.can_execute


def test_report_masks_values_by_default(window, files):
    import_file(window, files[0])
    window.report.generate()
    settle(window)
    sheets = window.report._sheets
    shown = " ".join(map(str, sheets["Inconsistências"].to_numpy().ravel()))
    assert "111.111.111-11" not in shown


def test_project_round_trip_keeps_steps_and_the_source(window, files, tmp_path):
    digest = hashlib.sha256(files[0].read_bytes()).hexdigest()
    import_file(window, files[0])
    apply(window, "collapse_spaces", columns=["nome"])
    expected = column(window, "nome")
    project = tmp_path / "trabalho.dataflow"
    assert window._save_to(project)
    assert not window.isWindowModified()
    assert len(load_project(project)) == 1

    window.new_project()
    assert window.stack.currentWidget() is window.start
    window.open_project(project)
    settle(window)
    assert column(window, "nome") == expected
    assert [s.operation for s in window.session.current.dataset.pipeline.steps] == [
        "collapse_spaces"
    ]
    assert hashlib.sha256(files[0].read_bytes()).hexdigest() == digest


def test_project_with_a_missing_source_is_not_overwritten(window, files, tmp_path, monkeypatch):
    for path in files:
        import_file(window, path)
    project = tmp_path / "trabalho.dataflow"
    window._save_to(project)
    files[1].unlink()
    monkeypatch.setattr(
        main_module.QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", ""))
    )
    window.open_project(project)
    settle(window)
    assert [item.dataset.name for item in window.session.items] == ["clientes_a"]
    assert "clientes_b" in window.errors[-1]
    assert window._project_path is None


def test_unsupported_and_broken_files_are_explained(window, tmp_path):
    unknown = tmp_path / "foto.png"
    unknown.write_bytes(b"x")
    window.open_paths([unknown])
    assert "foto.png" in window.errors[-1]
    broken = tmp_path / "planilha.xlsx"
    broken.write_bytes(b"nao e uma planilha")
    window.open_paths([broken])
    settle(window)
    assert len(window.errors) == 2
    assert window.session.items == []


def test_every_page_and_help_dialog_opens(window, files):
    import_file(window, files[0])
    for key in (page[0] for _, pages in main_module.PAGE_GROUPS for page in pages):
        window.show_page(key)
        QApplication.processEvents()
        assert window.stack.currentWidget().isVisible()
    window.guide_action.trigger()
    window.shortcuts_action.trigger()
    window.about_action.trigger()
    assert len(window.dialogs) == 4
    for dialog in window.dialogs[1:]:
        dialog.close()


def test_style_works_in_folder_with_spaces_and_accents(app, tmp_path, monkeypatch):
    def draw():
        box = QCheckBox("Opção")
        box.setChecked(True)
        box.resize(box.sizeHint())
        return box.grab().toImage()

    expected = draw()
    folder = tmp_path / "Programas (cópia) d'água" / "resources"
    shutil.copytree(theme.RESOURCES, folder)
    with monkeypatch.context() as patch:
        patch.setattr(theme, "RESOURCES", folder)
        theme.apply_theme(app)
        moved = draw()
    theme.apply_theme(app)
    assert moved == expected


def test_only_the_next_migration_step_is_highlighted(window, files, tmp_path):
    import_file(window, files[0])
    page = window.migration
    steps = [page._connect, page._simulate, page._execute]

    def highlighted():
        return [step.text() for step in steps if step.property("role") == "primary"]

    assert highlighted() == ["Conectar ao destino"]
    page.form.path.setText(str(tmp_path / "destino.db"))
    page.connect_destination()
    settle(window)
    assert highlighted() == ["Simular"]
    page.run_simulation()
    settle(window)
    assert highlighted() == ["Executar migração…"]


def test_names_in_highlighted_figures_are_not_read_as_html(app):
    text = widgets.label()
    widgets.set_figures(text, ["1.234 registros", "Igual: 5"], ["Colunas vazias: <b>x</b>"])
    assert "<b>1.234</b>" in text.text() and "<b>5</b>" in text.text()
    assert "&lt;b&gt;x&lt;/b&gt;" in text.text()
