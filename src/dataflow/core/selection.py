"""Ordenação, pesquisa e filtros da tabela. Trabalham com posições, sem alterar os dados."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

from .dates import parse_date
from .numbers import parse_number
from .tasks import TaskContext
from .values import blank_mask, comparable, format_value, is_blank

OPERATORS = {
    "contains": "contém",
    "not_contains": "não contém",
    "equals": "igual a",
    "different": "diferente de",
    "starts": "começa com",
    "greater": "maior que",
    "less": "menor que",
    "blank": "está vazio",
    "filled": "está preenchido",
}
WITHOUT_VALUE = {"blank", "filled"}


@dataclass(frozen=True)
class Condition:
    column: str
    operator: str
    value: str = ""

    @property
    def label(self) -> str:
        text = f"{self.column} {OPERATORS[self.operator]}"
        return text if self.operator in WITHOUT_VALUE else f"{text} “{self.value}”"


def _order_key(value: Any) -> Any:
    """Número ou data comparável; None quando o valor não é nem um nem outro."""
    number = parse_number(value)
    if not number.problem:
        return ("n", number.value)
    if isinstance(value, (dt.date, str)):
        date = parse_date(value, "dmy")
        if not date.problem:
            return ("d", date.value.isoformat())
    return None


def _matches(series: pd.Series, condition: Condition) -> np.ndarray:
    if condition.operator == "blank":
        return blank_mask(series)
    if condition.operator == "filled":
        return ~blank_mask(series)
    wanted = condition.value.casefold()
    if condition.operator in ("greater", "less"):
        limit = _order_key(condition.value)
        greater = condition.operator == "greater"

        def test(value: Any) -> bool:
            if is_blank(value):
                return False
            key = _order_key(value)
            if limit and key and key[0] == limit[0]:
                return key > limit if greater else key < limit
            if limit:
                return False
            text = format_value(value).casefold()
            return text > wanted if greater else text < wanted
    elif condition.operator in ("equals", "different"):
        same = condition.operator == "equals"

        def test(value: Any) -> bool:
            return (comparable(value).casefold() == wanted) is same
    elif condition.operator == "starts":

        def test(value: Any) -> bool:
            return format_value(value).casefold().startswith(wanted)
    else:
        inside = condition.operator == "contains"

        def test(value: Any) -> bool:
            return (wanted in format_value(value).casefold()) is inside

    memo: dict[Any, bool] = {}
    output = np.empty(len(series), dtype=bool)
    for i, value in enumerate(series.tolist()):
        key = value if type(value) is str else (type(value), str(value))
        found = memo.get(key)
        if found is None:
            found = memo[key] = test(value)
        output[i] = found
    return output


def _sort_key(value: Any) -> tuple:
    if isinstance(value, bool):
        return (0, value)
    if isinstance(value, (int, float, Decimal)):
        return (1, value)
    if isinstance(value, dt.datetime):
        return (2, value.isoformat())
    if isinstance(value, dt.date):
        return (2, value.isoformat())
    return (3, format_value(value).casefold())


def select_rows(
    df: pd.DataFrame,
    search: str = "",
    conditions: tuple[Condition, ...] = (),
    only_rows: pd.Index | None = None,
    sort_column: str | None = None,
    descending: bool = False,
    context: TaskContext | None = None,
) -> np.ndarray:
    """Posições visíveis, já ordenadas. Vazios ficam sempre no fim."""
    context = context or TaskContext()
    mask = np.ones(len(df), dtype=bool)
    if only_rows is not None:
        mask &= df.index.isin(only_rows)
    for condition in conditions:
        context.check()
        if condition.column in df.columns:
            mask &= _matches(df[condition.column], condition)
    if search:
        found = np.zeros(len(df), dtype=bool)
        for name in df.columns:
            context.check()
            found |= _matches(df[name], Condition(name, "contains", search))
        mask &= found
    positions = np.flatnonzero(mask)
    if sort_column is None or sort_column not in df.columns:
        return positions
    values = df[sort_column].to_numpy()[positions]
    keys = [None if is_blank(v) else _sort_key(v) for v in values]
    filled = [i for i, key in enumerate(keys) if key is not None]
    blanks = [i for i, key in enumerate(keys) if key is None]
    filled.sort(key=keys.__getitem__, reverse=descending)
    context.check()
    return positions[np.array(filled + blanks, dtype="int64")]
