"""Cancelamento e progresso compartilhados pelas operações demoradas."""

from __future__ import annotations

import threading
from collections.abc import Callable


class CancelledError(Exception):
    """A operação foi interrompida a pedido do usuário."""


class TaskContext:
    """Entregue às operações longas; não depende de interface gráfica."""

    def __init__(self, on_progress: Callable[[int, int, str], None] | None = None) -> None:
        self._cancelled = threading.Event()
        self._on_progress = on_progress

    def cancel(self) -> None:
        self._cancelled.set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def check(self) -> None:
        if self._cancelled.is_set():
            raise CancelledError("Operação cancelada.")

    def progress(self, done: int, total: int = 0, message: str = "") -> None:
        """Informa o andamento real. ``total=0`` significa total desconhecido."""
        self.check()
        if self._on_progress:
            self._on_progress(done, total, message)
