"""Representação dos valores, valores vazios e registro de inconsistências.

Todas as colunas usam dtype ``object`` com valores Python (str, int, Decimal, bool,
date, datetime ou None). Assim um valor que não pôde ser convertido continua na
célula com o conteúdo original, em vez de virar NaN, e valores monetários nunca
passam por float.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable, Sequence
from decimal import Decimal
from typing import Any, NamedTuple

import numpy as np
import pandas as pd

ERROR = "erro"
WARNING = "aviso"
INFO = "info"

ISSUE_COLUMNS = ["row", "column", "category", "severity", "reason", "value", "suggestion"]

_SPACES = re.compile(r"\s+")


class Outcome(NamedTuple):
    """Resultado da conversão de um valor. Com ``problem``, ``value`` é o que fica na célula."""

    value: Any
    problem: str | None = None
    category: str = ""
    severity: str = ERROR
    suggestion: str = ""


def object_series(values: Sequence[Any], index: pd.Index, name: str | None = None) -> pd.Series:
    data = np.empty(len(values), dtype=object)
    data[:] = values
    return pd.Series(data, index=index, name=name, dtype=object)


def frame_from_columns(columns: dict[str, Sequence[Any]], index: pd.Index) -> pd.DataFrame:
    series = {name: object_series(values, index) for name, values in columns.items()}
    return pd.DataFrame(series, index=index, columns=list(columns), dtype=object)


def amount(count: int, one: str, many: str) -> str:
    """Quantidade com o substantivo no número certo: “1 registro”, “2 registros”."""
    return f"{count:n} {one if count == 1 else many}"


def is_null(value: Any) -> bool:
    return value is None or value is pd.NaT or (isinstance(value, float) and value != value)


def is_blank(value: Any) -> bool:
    """Nulo, texto vazio ou só espaços. Zero e False não são vazios."""
    if type(value) is str:
        return not value or value.isspace()
    return is_null(value)


def blank_kind(value: Any, markers: Iterable[str] = ()) -> str | None:
    if value is None or value is pd.NaT:
        return "nulo"
    if isinstance(value, float) and value != value:
        return "NaN"
    if type(value) is str:
        if not value:
            return "texto vazio"
        if value.isspace():
            return "apenas espaços"
        if value.strip() in markers:
            return "marcador"
    return None


def blank_mask(series: pd.Series) -> np.ndarray:
    return np.fromiter((is_blank(v) for v in series.array), dtype=bool, count=len(series))


def format_value(value: Any) -> str:
    """Texto canônico: sem notação científica e com datas ISO."""
    if type(value) is str:
        return value
    if is_null(value):
        return ""
    if isinstance(value, bool):
        return "verdadeiro" if value else "falso"
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dt.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


def comparable(value: Any) -> str:
    """Texto para comparar chaves: 10, 10.0 e Decimal('10.00') são o mesmo número."""
    if isinstance(value, float) and value == value and abs(value) != float("inf"):
        value = Decimal(repr(value))
    if isinstance(value, Decimal) and value.is_finite():
        value = value.normalize() + 0
    return format_value(value)


def collapse_spaces(text: str) -> str:
    return _SPACES.sub(" ", text).strip()


def same_value(left: Any, right: Any) -> bool:
    if left is right:
        return True
    if type(left) is not type(right):
        return is_null(left) and is_null(right)
    if isinstance(left, Decimal):
        # 1.5 e 1.50 têm o mesmo valor, mas a escala exibida e exportada muda.
        return left.as_tuple() == right.as_tuple()
    return left == right


def mask_value(value: Any) -> str:
    """Oculta o conteúdo preservando formato e tamanho, para relatórios compartilháveis."""
    text = format_value(value)
    visible = [i for i, char in enumerate(text) if char.isalnum()]
    keep = {visible[0], visible[-1]} if len(visible) > 3 else set()
    return "".join("*" if c.isalnum() and i not in keep else c for i, c in enumerate(text))


def empty_issues() -> pd.DataFrame:
    return pd.DataFrame({name: pd.Series(dtype=object) for name in ISSUE_COLUMNS})


def make_issues(rows: list[tuple]) -> pd.DataFrame:
    """Monta a tabela de inconsistências; cada tupla segue a ordem de ISSUE_COLUMNS."""
    if not rows:
        return empty_issues()
    columns = list(zip(*rows, strict=True))
    index = pd.RangeIndex(len(rows))
    data = {
        name: object_series(values, index)
        for name, values in zip(ISSUE_COLUMNS, columns, strict=True)
    }
    return pd.DataFrame(data)


def join_issues(parts: Iterable[pd.DataFrame]) -> pd.DataFrame:
    parts = [part for part in parts if len(part)]
    if not parts:
        return empty_issues()
    return pd.concat(parts, ignore_index=True)


def convert_values(
    series: pd.Series, convert: Callable[[Any], Outcome], skip_blank: bool = True
) -> tuple[pd.Series, list[tuple]]:
    """Aplica ``convert`` uma vez por valor distinto e devolve a coluna e os problemas.

    A chave inclui tipo e texto porque 1, True e Decimal('1.00') são iguais em Python.
    """
    memo: dict[Any, Outcome] = {}
    output: list[Any] = []
    problems: list[tuple] = []
    append = output.append
    name = series.name
    for row, value in zip(series.index.tolist(), series.tolist(), strict=True):
        if skip_blank and is_blank(value):
            append(value)
            continue
        key = value if type(value) is str else (type(value), str(value))
        outcome = memo.get(key)
        if outcome is None:
            outcome = memo[key] = convert(value)
        append(outcome.value)
        if outcome.problem:
            problems.append(
                (
                    row,
                    name,
                    outcome.category,
                    outcome.severity,
                    outcome.problem,
                    value,
                    outcome.suggestion,
                )
            )
    return object_series(output, series.index, name), problems
