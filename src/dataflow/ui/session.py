"""Estado aberto na janela: bases, resultado atual de cada uma e diagnóstico."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
from PySide6.QtCore import QObject, Signal

from ..core.pipeline import PipelineResult, Preview, Step, build_preview
from ..core.project import Dataset, ImportedData
from ..core.quality import QualityReport, analyze
from ..core.tasks import TaskContext
from ..core.values import empty_issues, join_issues
from ..database.migration import MigrationPlan, MigrationResult
from ..database.postgres import PostgresSettings
from .preferences import Preferences
from .tasks import TaskRunner

# Acima disso o diagnóstico só roda quando pedido, para não atrasar cada etapa aplicada.
AUTO_ANALYZE_ROWS = 20_000


@dataclass
class IssueIndex:
    """Inconsistências de importação, etapas e diagnóstico, consultáveis por célula."""

    table: pd.DataFrame = field(default_factory=empty_issues)
    cells: dict[tuple[int, str], list[tuple[str, str, object]]] = field(default_factory=dict)
    duplicate_rows: frozenset[int] = frozenset()


def build_issue_index(
    dataset: Dataset, result: PipelineResult, quality: QualityReport | None = None
) -> IssueIndex:
    parts = [dataset.import_issues, result.issues]
    if quality:
        parts.append(quality.issues)
    table = join_issues(parts).drop_duplicates(["row", "column", "category", "reason"])
    table = table[table["row"].isin(result.df.index)].reset_index(drop=True)
    cells: dict[tuple[int, str], list[tuple[str, str, object]]] = {}
    # Vazios já têm aparência própria na tabela.
    visible = table[table["category"] != "Campo vazio"]
    for row, column, _, severity, reason, value, _ in visible.itertuples(index=False, name=None):
        cells.setdefault((row, column), []).append((severity, reason, value))
    duplicated = quality.duplicates.groups.index.tolist() if quality else ()
    return IssueIndex(table, cells, frozenset(duplicated))


@dataclass(eq=False)
class OpenDataset:
    dataset: Dataset
    result: PipelineResult
    issues: IssueIndex
    quality: QualityReport | None = None
    migration: tuple[MigrationPlan, MigrationResult] | None = None

    @property
    def df(self) -> pd.DataFrame:
        return self.result.df


def open_dataset(
    data: ImportedData,
    steps: list[Step] | None = None,
    assigned: dict[str, str] | None = None,
    context: TaskContext | None = None,
) -> OpenDataset:
    """Prepara uma base recém-lida. Roda na tarefa de importação, fora da thread gráfica."""
    dataset = Dataset(data)
    dataset.assigned_types = assigned or {}
    if steps:
        dataset.pipeline.commit(steps)
    result = dataset.pipeline.run(context=context)
    return OpenDataset(dataset, result, build_issue_index(dataset, result))


class Session(QObject):
    datasets_changed = Signal()
    current_changed = Signal()
    data_changed = Signal()
    quality_changed = Signal()

    def __init__(self, runner: TaskRunner, preferences: Preferences) -> None:
        super().__init__(runner)
        self.runner = runner
        self.preferences = preferences
        self.items: list[OpenDataset] = []
        self.current: OpenDataset | None = None
        self.modified = False
        # Última conexão informada, senha inclusive. Vive só na memória.
        self.postgres = PostgresSettings()

    @property
    def source_paths(self) -> list[Path]:
        return [p for item in self.items if (p := item.dataset.source_path)]

    def add(self, item: OpenDataset) -> None:
        names = {other.dataset.name for other in self.items}
        base, number = item.dataset.name, 2
        while item.dataset.name in names:
            item.dataset.name = f"{base} ({number})"
            number += 1
        self.items.append(item)
        self.modified = True
        self.current = item
        self.datasets_changed.emit()
        self.current_changed.emit()

    def select(self, item: OpenDataset) -> None:
        if item is not self.current:
            self.current = item
            self.current_changed.emit()

    def remove(self, item: OpenDataset) -> None:
        self.items.remove(item)
        self.modified = True
        if item is self.current:
            self.current = self.items[-1] if self.items else None
        self.datasets_changed.emit()
        self.current_changed.emit()

    def clear(self) -> None:
        self.items = []
        self.current = None
        self.modified = False
        self.datasets_changed.emit()
        self.current_changed.emit()

    def preview(
        self,
        steps: list[Step],
        focus: str | None,
        done: Callable[[Preview, IssueIndex], None],
        failed: Callable[[str], None] | None = None,
    ) -> bool:
        dataset = self.current.dataset

        def work(context: TaskContext) -> tuple[Preview, IssueIndex]:
            preview = build_preview(dataset.pipeline, steps, focus, context)
            return preview, build_issue_index(dataset, preview.result)

        return self.runner.run("Calculando prévia", work, lambda found: done(*found), failed)

    def commit(self, preview: Preview, issues: IssueIndex) -> None:
        """Confirma exatamente o resultado que foi mostrado na prévia."""
        self.current.dataset.pipeline.commit(preview.steps)
        self._replace_result(self.current, preview.result, issues)

    def move_history(self, forward: bool) -> None:
        item = self.current
        if item is None:
            return
        dataset, pipeline = item.dataset, item.dataset.pipeline
        if not (pipeline.can_redo if forward else pipeline.can_undo):
            return
        steps = pipeline.neighbor_steps(forward)

        def work(context: TaskContext) -> tuple[PipelineResult, IssueIndex]:
            result = pipeline.run(steps, context)
            return result, build_issue_index(dataset, result)

        def done(found: tuple[PipelineResult, IssueIndex]) -> None:
            # O histórico só anda depois do cálculo: cancelar no meio não deixa nada desalinhado.
            if forward:
                pipeline.redo()
            else:
                pipeline.undo()
            self._replace_result(item, *found)

        self.runner.run("Refazendo" if forward else "Desfazendo", work, done)

    def _replace_result(
        self, item: OpenDataset, result: PipelineResult, issues: IssueIndex
    ) -> None:
        item.result, item.issues, item.quality = result, issues, None
        self.modified = True
        self.data_changed.emit()
        self.auto_analyze()

    def auto_analyze(self) -> None:
        item = self.current
        if (
            item
            and item.quality is None
            and len(item.df) <= AUTO_ANALYZE_ROWS
            and self.preferences.flag("auto_analyze", True)
        ):
            self.analyze()

    def auto_analyze_again(self) -> None:
        """As regras do diagnóstico mudaram: os resultados anteriores não valem mais."""
        for item in self.items:
            item.quality = None
        self.quality_changed.emit()
        self.auto_analyze()

    def analyze(self, then: Callable[[], None] | None = None) -> bool:
        item = self.current
        if item is None:
            return False
        dataset, result = item.dataset, item.result
        assigned, markers = dict(dataset.assigned_types), self.preferences.null_markers

        def work(context: TaskContext) -> tuple[QualityReport, IssueIndex]:
            report = analyze(result.df, assigned, markers, context)
            return report, build_issue_index(dataset, result, report)

        def done(found: tuple[QualityReport, IssueIndex]) -> None:
            item.quality, item.issues = found
            self.quality_changed.emit()
            if then:
                then()

        return self.runner.run("Analisando qualidade", work, done)
