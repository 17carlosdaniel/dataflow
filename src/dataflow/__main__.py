"""Inicialização do aplicativo."""

from __future__ import annotations

import ctypes
import locale
import sys
import traceback
from pathlib import Path
from types import TracebackType

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .ui import theme
from .ui.main_window import MainWindow
from .ui.tasks import show_error


def create_app(arguments: list[str]) -> QApplication:
    if sys.platform == "win32":
        # Identidade própria na barra de tarefas; sem isso o Windows agrupa com o Python.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DataFlow.DataFlow")
    app = QApplication(arguments)
    app.setApplicationName("DataFlow")
    app.setWindowIcon(QIcon(str(theme.RESOURCES / "dataflow.ico")))
    QLocale.setDefault(QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil))
    try:
        # Separador de milhar brasileiro nas contagens formatadas com ":n".
        locale.setlocale(locale.LC_NUMERIC, "pt_BR")
    except locale.Error:
        locale.setlocale(locale.LC_NUMERIC, "")
    translator = QTranslator(app)
    folder = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if translator.load("qtbase_pt_BR", folder):
        app.installTranslator(translator)
    theme.apply_theme(app)
    return app


def main() -> int:
    app = create_app(sys.argv)
    window = MainWindow()

    def report(
        kind: type[BaseException], error: BaseException, trace: TracebackType | None
    ) -> None:
        # Só o tipo e as linhas de código: a mensagem poderia conter dados do usuário.
        details = "".join(traceback.format_tb(trace))
        show_error(
            window,
            "Erro inesperado",
            f"Ocorreu um erro inesperado ({kind.__name__}). Os arquivos de origem não foram "
            "alterados. Salve o projeto e reinicie o programa.",
            details,
        )

    sys.excepthook = report
    window.show()
    paths = [Path(argument).resolve() for argument in sys.argv[1:] if Path(argument).is_file()]
    if paths:
        window.open_paths(paths)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
