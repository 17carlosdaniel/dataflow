"""Etapas aplicadas sobre a base original, com histórico, prévia e receitas.

A base original nunca muda. O estado atual é sempre o resultado de executar as etapas
ativas; poucos resultados intermediários ficam em cache e o restante é recalculado.
Colunas não alteradas são compartilhadas entre resultados (copy-on-write do pandas).
"""

from __future__ import annotations

import json
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import Any

import pandas as pd

from .operations import OPERATIONS, OperationError, Param
from .tasks import TaskContext
from .values import empty_issues, is_blank, join_issues, object_series, same_value

RECIPE_VERSION = 1
_CACHED_FRAMES = 4


class RecipeError(Exception):
    """Receita inválida, incompatível ou com colunas ausentes."""


@dataclass(frozen=True)
class Step:
    operation: str
    params: dict[str, Any]
    enabled: bool = True
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def title(self) -> str:
        return OPERATIONS[self.operation].describe(self.params)


@dataclass
class StepReport:
    step: Step
    issues: pd.DataFrame
    note: str


@dataclass
class PipelineResult:
    df: pd.DataFrame
    reports: list[StepReport]

    @property
    def issues(self) -> pd.DataFrame:
        return join_issues(report.issues for report in self.reports)


@dataclass
class StepProblem:
    position: int
    step: Step
    reason: str


def _check_param(param: Param, value: Any) -> Any:
    """Valida e normaliza um parâmetro vindo da interface ou de um arquivo."""

    def fail(message: str) -> OperationError:
        return OperationError(f"{param.label}: {message}")

    if param.kind in ("columns", "rows"):
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            value = [value]
        expected = str if param.kind == "columns" else int
        if not isinstance(value, (list, tuple)) or not all(type(v) is expected for v in value):
            raise fail("lista inválida.")
        if not value and not param.optional:
            raise fail("selecione ao menos um item.")
        return list(dict.fromkeys(value))
    if param.kind == "choice":
        if value not in (param.choices or {}):
            raise fail(f"opção desconhecida ({value}).")
        return value
    if param.kind == "bool":
        if not isinstance(value, bool):
            raise fail("esperado verdadeiro ou falso.")
        return value
    if param.kind == "int":
        if value is None and param.optional:
            return None
        if type(value) is not int or not 0 <= value <= 100_000:
            raise fail("número inteiro inválido.")
        return value
    if value is None and param.optional:
        return value
    if not isinstance(value, str):
        raise fail("texto inválido.")
    if not value and not param.optional:
        raise fail("preenchimento obrigatório.")
    return value


def make_step(operation: str, enabled: bool = True, **params: Any) -> Step:
    spec = OPERATIONS.get(operation)
    if spec is None:
        raise OperationError(f"Operação desconhecida: {operation}")
    names = {param.name for param in spec.params}
    if "columns" in names and "columns" not in params and "column" in params:
        params["columns"] = params.pop("column")
    unknown = set(params) - names
    if unknown:
        raise OperationError(f"{spec.label}: parâmetro desconhecido “{min(unknown)}”.")
    checked = {}
    for param in spec.params:
        value = params.get(param.name, param.default)
        hidden = param.show_if and checked.get(param.show_if[0]) not in param.show_if[1]
        checked[param.name] = param.default if hidden else _check_param(param, value)
    return Step(operation, checked, enabled)


def _missing_columns(step: Step, columns: list[str]) -> list[str]:
    missing = []
    for param in OPERATIONS[step.operation].params:
        if param.kind in ("column", "columns"):
            used = step.params[param.name]
            used = [used] if isinstance(used, str) else used
            missing += [name for name in used if name not in columns]
    return missing


def check_steps(columns: list[str], steps: list[Step]) -> list[StepProblem]:
    """Simula só os nomes de coluna e aponta as etapas que deixariam de funcionar."""
    problems = []
    for position, step in enumerate(steps):
        if not step.enabled:
            continue
        missing = _missing_columns(step, columns)
        if missing:
            problems.append(StepProblem(position, step, "Coluna ausente: " + ", ".join(missing)))
            continue
        try:
            columns = OPERATIONS[step.operation].schema(list(columns), step.params)
        except OperationError as error:
            problems.append(StepProblem(position, step, str(error)))
    return problems


class Pipeline:
    def __init__(self, original: pd.DataFrame, steps: list[Step] | None = None) -> None:
        self.original = original
        self._history: list[tuple[Step, ...]] = [tuple(steps or ())]
        self._position = 0
        self._frames: OrderedDict[tuple[str, ...], pd.DataFrame] = OrderedDict()
        self._reports: dict[tuple[str, ...], StepReport] = {}

    @property
    def steps(self) -> list[Step]:
        return list(self._history[self._position])

    @property
    def can_undo(self) -> bool:
        return self._position > 0

    @property
    def can_redo(self) -> bool:
        return self._position < len(self._history) - 1

    def neighbor_steps(self, forward: bool) -> list[Step]:
        """Etapas do estado seguinte ou anterior do histórico, sem se mover até ele."""
        return list(self._history[self._position + (1 if forward else -1)])

    def commit(self, steps: list[Step]) -> None:
        del self._history[self._position + 1 :]
        self._history.append(tuple(steps))
        self._position += 1

    def undo(self) -> None:
        if self.can_undo:
            self._position -= 1

    def redo(self) -> None:
        if self.can_redo:
            self._position += 1

    def with_step(self, step: Step) -> list[Step]:
        return [*self.steps, step]

    def with_replaced(self, uid: str, step: Step) -> list[Step]:
        return [step if s.uid == uid else s for s in self.steps]

    def without(self, uid: str) -> list[Step]:
        return [s for s in self.steps if s.uid != uid]

    def with_toggled(self, uid: str) -> list[Step]:
        return [replace(s, enabled=not s.enabled) if s.uid == uid else s for s in self.steps]

    def columns_before(self, uid: str | None) -> list[str]:
        """Colunas disponíveis para uma etapa (ou para uma nova, no fim da lista)."""
        columns = list(self.original.columns)
        for step in self.steps:
            if step.uid == uid:
                break
            if step.enabled and not _missing_columns(step, columns):
                columns = OPERATIONS[step.operation].schema(list(columns), step.params)
        return columns

    def run(
        self, steps: list[Step] | None = None, context: TaskContext | None = None
    ) -> PipelineResult:
        context = context or TaskContext()
        active = [s for s in (self.steps if steps is None else steps) if s.enabled]
        problems = check_steps(list(self.original.columns), active)
        if problems:
            first = problems[0]
            raise OperationError(f"Etapa “{first.step.title}”: {first.reason}")
        keys = [tuple(s.uid for s in active[:n]) for n in range(len(active) + 1)]

        start = len(active)
        while start and (
            keys[start] not in self._frames
            or any(key not in self._reports for key in keys[1 : start + 1])
        ):
            start -= 1
        df = self._frames[keys[start]] if start else self.original
        for position in range(start, len(active)):
            step = active[position]
            context.progress(position, len(active), step.title)
            result = OPERATIONS[step.operation].run(df, step.params)
            df = result.df
            self._reports[keys[position + 1]] = StepReport(step, result.issues, result.note)
        context.check()
        if active:
            self._frames[keys[-1]] = df
            self._frames.move_to_end(keys[-1])
            while len(self._frames) > _CACHED_FRAMES:
                self._frames.popitem(last=False)
            kept = {key[:n] for key in self._frames for n in range(1, len(key) + 1)}
            self._reports = {key: r for key, r in self._reports.items() if key in kept}
        return PipelineResult(df, [self._reports[key] for key in keys[1:]])

    def source_columns(self) -> dict[str, str]:
        """Nome atual → nome na base original, acompanhando renomeações."""
        origin = {name: name for name in self.original.columns}
        for step in self.steps:
            if step.enabled and step.operation == "rename_column":
                old, new = step.params["column"], step.params["new_name"].strip()
                if old in origin:
                    origin[new] = origin.pop(old)
        return origin


# --- Prévia ---------------------------------------------------------------------------------

CHANGE_COLUMNS = ["row", "column", "before", "after", "kind"]


@dataclass
class Preview:
    """Diferenças entre o estado atual e o proposto, calculadas na base inteira."""

    steps: list[Step]
    result: PipelineResult
    changes: pd.DataFrame
    removed: pd.Index
    added_columns: list[str]
    removed_columns: list[str]
    changed_rows: int
    unchanged_rows: int
    issues: pd.DataFrame
    note: str


def compare_frames(before: pd.DataFrame, after: pd.DataFrame) -> pd.DataFrame:
    """Lista célula a célula o que mudou nos registros que continuam existindo."""
    common = before.index.intersection(after.index, sort=False)
    old = before if len(common) == len(before) else before.loc[common]
    new = after if after.index.equals(common) else after.loc[common]
    rows = common.tolist()
    found: list[tuple] = []
    for name in after.columns:
        if name in before.columns:
            left, right = old[name].tolist(), new[name].tolist()
            found += [
                (row, name, a, b, "alterado")
                for row, a, b in zip(rows, left, right, strict=True)
                if a is not b and not same_value(a, b)
            ]
        else:
            found += [
                (row, name, None, value, "nova coluna")
                for row, value in zip(rows, new[name].tolist(), strict=True)
                if not is_blank(value)
            ]
    index = pd.RangeIndex(len(found))
    columns = list(zip(*found, strict=True)) if found else [[] for _ in CHANGE_COLUMNS]
    return pd.DataFrame(
        {
            name: object_series(values, index)
            for name, values in zip(CHANGE_COLUMNS, columns, strict=True)
        }
    )


def build_preview(
    pipeline: Pipeline,
    steps: list[Step],
    focus: str | None = None,
    context: TaskContext | None = None,
) -> Preview:
    """Executa ``steps`` de verdade e compara; aplicar depois só confirma esse resultado.

    ``focus`` é a etapa em edição: as inconsistências mostradas são só as dela.
    """
    context = context or TaskContext()
    current = pipeline.run(context=context).df
    result = pipeline.run(steps, context)
    context.check()
    changes = compare_frames(current, result.df)
    removed = current.index.difference(result.df.index, sort=False)
    reports = [r for r in result.reports if focus is None or r.step.uid == focus]
    changed = changes["row"].nunique()
    return Preview(
        steps=steps,
        result=result,
        changes=changes,
        removed=removed,
        added_columns=[c for c in result.df.columns if c not in current.columns],
        removed_columns=[c for c in current.columns if c not in result.df.columns],
        changed_rows=changed,
        unchanged_rows=len(current) - len(removed) - changed,
        issues=join_issues(r.issues for r in reports) if reports else empty_issues(),
        note=" · ".join(r.note for r in reports if r.note),
    )


# --- Receitas -------------------------------------------------------------------------------


def steps_to_dicts(steps: list[Step]) -> list[dict[str, Any]]:
    output = []
    for step in steps:
        item = {"operation": step.operation, **step.params}
        if not step.enabled:
            item["enabled"] = False
        output.append(item)
    return output


def steps_from_dicts(items: Any) -> list[Step]:
    if not isinstance(items, list):
        raise RecipeError("A lista de etapas é inválida.")
    steps = []
    for number, item in enumerate(items, start=1):
        if not isinstance(item, dict) or not isinstance(item.get("operation"), str):
            raise RecipeError(f"Etapa {number}: estrutura inválida.")
        params = dict(item)
        operation = params.pop("operation")
        enabled = params.pop("enabled", True)
        if not isinstance(enabled, bool):
            raise RecipeError(f"Etapa {number}: “enabled” deve ser verdadeiro ou falso.")
        try:
            steps.append(make_step(operation, enabled, **params))
        except (OperationError, TypeError) as error:
            raise RecipeError(f"Etapa {number}: {error}") from error
    return steps


def recipe_to_json(name: str, steps: list[Step]) -> tuple[str, list[Step]]:
    """Devolve o JSON e as etapas deixadas de fora por dependerem de registros da base."""
    portable = [s for s in steps if OPERATIONS[s.operation].portable]
    skipped = [s for s in steps if not OPERATIONS[s.operation].portable]
    content = {"version": RECIPE_VERSION, "name": name, "steps": steps_to_dicts(portable)}
    return json.dumps(content, ensure_ascii=False, indent=2), skipped


def recipe_from_json(text: str) -> tuple[str, list[Step]]:
    try:
        content = json.loads(text)
    except ValueError as error:
        raise RecipeError("O arquivo não é um JSON válido.") from error
    if not isinstance(content, dict) or "steps" not in content:
        raise RecipeError("O arquivo não é uma receita do DataFlow.")
    if content.get("version") != RECIPE_VERSION:
        raise RecipeError(
            f"Versão de receita não suportada: {content.get('version')} "
            f"(esperada: {RECIPE_VERSION})."
        )
    steps = steps_from_dicts(content["steps"])
    if any(not OPERATIONS[s.operation].portable for s in steps):
        raise RecipeError("Receitas não podem conter correções manuais de registros.")
    return str(content.get("name", "")), steps
