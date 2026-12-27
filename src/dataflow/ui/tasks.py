"""Execução de trabalho pesado fora da thread gráfica, uma tarefa por vez."""

from __future__ import annotations

import sys
import traceback
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget

from ..core.compare import CompareError
from ..core.operations import OperationError
from ..core.pipeline import RecipeError
from ..core.project import ProjectError
from ..core.tasks import CancelledError, TaskContext
from ..database.schema import DatabaseError
from ..io.common import FileError
from .widgets import message_box

KNOWN_ERRORS = (FileError, DatabaseError, OperationError, CompareError, RecipeError, ProjectError)


class _Signals(QObject):
    # float porque int de sinal tem 32 bits e o progresso pode ser o tamanho de um arquivo.
    progress = Signal(float, float, str)
    finished = Signal(object)
    failed = Signal(object, str)


class _Job(QRunnable):
    def __init__(self, work: Callable[[TaskContext], Any]) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.signals = _Signals()
        self.context = TaskContext(self.signals.progress.emit)
        self._work = work

    def run(self) -> None:
        try:
            result = self._work(self.context)
        except BaseException as error:
            # Só arquivos e linhas: a mensagem de exceções inesperadas pode conter dados.
            frames = "".join(traceback.format_tb(error.__traceback__))
            self.signals.failed.emit(error, frames)
        else:
            self.signals.finished.emit(result)


class TaskRunner(QObject):
    started = Signal(str)
    progressed = Signal(float, float, str)
    ended = Signal()
    cancelled = Signal(str)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        # Desenhar a tabela faz centenas de chamadas curtas ao Python, e cada uma disputa o GIL
        # com a tarefa. Com o intervalo padrão de 5 ms, a janela travava por mais de um segundo.
        sys.setswitchinterval(0.0005)
        self._job: _Job | None = None
        self._title = ""

    @property
    def busy(self) -> bool:
        return self._job is not None

    def run(
        self,
        title: str,
        work: Callable[[TaskContext], Any],
        done: Callable[[Any], None],
        failed: Callable[[str], None] | None = None,
        writes: bool = False,
    ) -> bool:
        """Devolve False se outra tarefa estiver em andamento.

        ``writes`` marca tarefas que gravam: se terminaram antes de perceber o cancelamento,
        o resultado é apresentado como é, em vez de anunciar um cancelamento que não ocorreu.
        """
        if self._job:
            return False
        job = _Job(work)
        self._job, self._title = job, title

        def finish(result: Any) -> None:
            self._release()
            if job.context.cancelled and not writes:
                self.cancelled.emit(title)
            else:
                done(result)

        def fail(error: BaseException, frames: str) -> None:
            self._release()
            if isinstance(error, CancelledError):
                self.cancelled.emit(title)
                return
            if isinstance(error, KNOWN_ERRORS):
                message, details = str(error), ""
            elif isinstance(error, MemoryError):
                message, details = "Memória insuficiente para concluir a operação.", ""
            else:
                message = f"Erro inesperado ({type(error).__name__}). Nada foi alterado."
                details = frames
            if failed:
                failed(message)
            else:
                show_error(self.parent(), title, message, details)

        queued = Qt.ConnectionType.QueuedConnection
        job.signals.progress.connect(self.progressed, queued)
        job.signals.finished.connect(finish, queued)
        job.signals.failed.connect(fail, queued)
        self.started.emit(title)
        self._pool.start(job)
        return True

    def _release(self) -> None:
        self._job = None
        self.ended.emit()

    def cancel(self) -> None:
        if self._job:
            self._job.context.cancel()

    def shutdown(self) -> None:
        """Cancela e espera: uma migração em curso precisa concluir o ROLLBACK."""
        self.cancel()
        self._pool.waitForDone()


class LatestTask(QObject):
    """Leituras refeitas quando as opções mudam: só o pedido mais recente chega à tela."""

    def __init__(self, runner: TaskRunner, parent: QWidget) -> None:
        super().__init__(parent)
        self._runner = runner
        self._pending: tuple | None = None
        self._number = 0
        runner.ended.connect(self._next)

    def request(
        self,
        title: str,
        work: Callable[[TaskContext], Any],
        done: Callable[[Any], None],
        failed: Callable[[str], None],
    ) -> None:
        self._number += 1
        number = self._number

        def only_if_current(action: Callable[[Any], None]) -> Callable[[Any], None]:
            return lambda value: action(value) if number == self._number else None

        self._pending = title, work, only_if_current(done), only_if_current(failed)
        self._next()

    def _next(self) -> None:
        if self._pending and not self._runner.busy:
            pending, self._pending = self._pending, None
            self._runner.run(*pending)

    def stop(self) -> None:
        self._number += 1
        self._pending = None


def show_error(parent: QWidget | None, title: str, message: str, details: str = "") -> None:
    box = message_box(parent, title, message, alert=True)
    if details:
        box.setDetailedText(details)
    box.exec()


class TaskIndicator(QWidget):
    """Mensagem, progresso real (ou indeterminado) e cancelamento."""

    def __init__(self, runner: TaskRunner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._label = QLabel()
        self._bar = QProgressBar()
        self._bar.setFixedSize(150, 14)
        self._bar.setTextVisible(False)
        self._cancel = QPushButton("Cancelar")
        self._cancel.clicked.connect(self._request_cancel)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.addWidget(self._label)
        layout.addWidget(self._bar)
        layout.addWidget(self._cancel)
        self._runner = runner
        runner.started.connect(self._start)
        runner.progressed.connect(self._update)
        runner.ended.connect(self.hide)
        self.hide()

    def _start(self, title: str) -> None:
        self._label.setText(f"{title}…")
        self._bar.setRange(0, 0)
        self._cancel.setEnabled(True)
        self.show()

    def _update(self, done: float, total: float, message: str) -> None:
        if not self._runner.busy or not self._cancel.isEnabled():
            return
        self._bar.setRange(0, 100 if total else 0)
        if total:
            self._bar.setValue(int(100 * done / total))
        if message:
            self._label.setText(message)

    def _request_cancel(self) -> None:
        self._label.setText("Cancelando…")
        self._cancel.setEnabled(False)
        self._runner.cancel()
