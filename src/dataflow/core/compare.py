"""Comparação entre duas bases por chave.

As chaves são classificadas antes de qualquer junção: só entram no confronto campo a
campo as que aparecem uma única vez em cada lado, então a junção é sempre 1:1.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any

import numpy as np
import pandas as pd

from .brazil import strip_accents
from .dates import parse_date
from .numbers import parse_number
from .tasks import TaskContext
from .values import amount, collapse_spaces, comparable, is_blank, object_series

EQUAL = "Igual"
CHANGED = "Alterado"
NEW = "Novo em B"
MISSING = "Ausente em B"
DUPLICATED = "Chave duplicada"
INVALID_KEY = "Chave vazia"
UNRELIABLE = "Sem correspondência confiável"
STATUSES = [EQUAL, CHANGED, NEW, MISSING, DUPLICATED, INVALID_KEY, UNRELIABLE]


class CompareError(Exception):
    pass


@dataclass
class CompareOptions:
    ignore_case: bool = False
    ignore_spaces: bool = False
    normalize_dates: bool = False
    date_order: str = "dmy"
    tolerance: Decimal = Decimal(0)
    number_style: str = "br"


@dataclass
class Comparison:
    """``records``: key, status, row_a, row_b, reason. ``differences``: um campo por linha."""

    records: pd.DataFrame
    differences: pd.DataFrame
    counts: dict[str, int]
    rows_a: int
    rows_b: int
    keys: list[tuple[str, str]]
    columns: list[tuple[str, str]] = field(default_factory=list)


def normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", strip_accents(str(name)).lower())


@dataclass
class ColumnMatch:
    source: str
    target: str | None
    exact: bool


def suggest_mapping(source: list[str], target: list[str]) -> list[ColumnMatch]:
    """Sugere pares por nome. Só nomes equivalentes são ``exact``; o resto pede revisão."""
    free = {name: normalize_name(name) for name in target}
    matches: dict[str, ColumnMatch] = {}
    for name in source:
        same = [t for t, normalized in free.items() if normalized == normalize_name(name)]
        chosen = name if name in same else (same[0] if len(same) == 1 else None)
        if chosen:
            matches[name] = ColumnMatch(name, chosen, True)
            del free[chosen]
    for name in source:
        if name in matches:
            continue
        scored = []
        words = set(re.split(r"[^a-z0-9]+", strip_accents(name).lower())) - {""}
        for candidate, normalized in free.items():
            ratio = SequenceMatcher(None, normalize_name(name), normalized).ratio()
            other = set(re.split(r"[^a-z0-9]+", strip_accents(candidate).lower())) - {""}
            shared = len(words & other) / max(len(words | other), 1)
            scored.append((max(ratio, 0.6 + 0.4 * shared if shared else 0), candidate))
        best = max(scored, default=(0, None))
        if best[0] >= 0.7:
            matches[name] = ColumnMatch(name, best[1], False)
            del free[best[1]]
        else:
            matches[name] = ColumnMatch(name, None, False)
    return [matches[name] for name in source]


def _key_columns(df: pd.DataFrame, names: list[str]) -> tuple[np.ndarray, np.ndarray]:
    parts = [[None if is_blank(v) else comparable(v).strip() for v in df[n].array] for n in names]
    keys = np.empty(len(df), dtype=object)
    keys[:] = [
        None
        if None in cells
        else " | ".join(cells)
        if len(cells) == 1
        else " | ".join(c.replace("|", "||") for c in cells)
        for cells in zip(*parts, strict=True)
    ]
    return keys, np.array([k is None for k in keys], dtype=bool)


def _loose_key(key: str) -> str:
    text = re.sub(r"[^a-z0-9|]", "", strip_accents(key).lower())
    return "|".join(part.lstrip("0") for part in text.split("|"))


def _normalizer(options: CompareOptions) -> Callable[[Any], Any]:
    def normalize(value: Any) -> Any:
        if is_blank(value):
            return None
        if options.normalize_dates and isinstance(value, (str, dt.date)):
            parsed = parse_date(value, options.date_order)
            if not parsed.problem:
                moment = parsed.value
                if isinstance(moment, dt.datetime) and moment.time() == dt.time():
                    moment = moment.date()
                return moment.isoformat()
        text = comparable(value)
        if options.ignore_spaces:
            text = collapse_spaces(text)
        if options.ignore_case:
            text = text.casefold()
        return text

    return normalize


def _within_tolerance(left: Any, right: Any, options: CompareOptions) -> bool:
    if is_blank(left) or is_blank(right):
        return False
    a = parse_number(left, options.number_style)
    b = parse_number(right, options.number_style)
    return not a.problem and not b.problem and abs(a.value - b.value) <= options.tolerance


def _map_distinct(values: list[Any], change: Callable[[Any], Any]) -> list[Any]:
    memo: dict[Any, Any] = {}
    output = []
    for value in values:
        key = value if type(value) is str else (type(value), str(value))
        if key not in memo:
            memo[key] = change(value)
        output.append(memo[key])
    return output


def compare(
    a: pd.DataFrame,
    b: pd.DataFrame,
    keys: list[tuple[str, str]],
    columns: list[tuple[str, str]],
    options: CompareOptions | None = None,
    context: TaskContext | None = None,
) -> Comparison:
    options = options or CompareOptions()
    context = context or TaskContext()
    if not keys:
        raise CompareError("Escolha ao menos uma coluna de chave.")
    for side, df, names in (
        ("A", a, [x for x, _ in keys + columns]),
        ("B", b, [y for _, y in keys + columns]),
    ):
        missing = [name for name in names if name not in df.columns]
        if missing:
            raise CompareError(f"A coluna “{missing[0]}” não existe na base {side}.")

    keys_a, blank_a = _key_columns(a, [x for x, _ in keys])
    keys_b, blank_b = _key_columns(b, [y for _, y in keys])
    context.check()
    side_a = pd.DataFrame({"key": pd.Series(keys_a, dtype=object), "row": a.index.to_numpy()})
    side_b = pd.DataFrame({"key": pd.Series(keys_b, dtype=object), "row": b.index.to_numpy()})
    repeated_a = side_a["key"].duplicated(keep=False).to_numpy() & ~blank_a
    repeated_b = side_b["key"].duplicated(keep=False).to_numpy() & ~blank_b
    set_repeated_a = set(keys_a[repeated_a])
    set_repeated_b = set(keys_b[repeated_b])

    records: list[tuple] = []
    unique_a: dict[str, Any] = {}
    unique_b: dict[str, Any] = {}
    for side, keys_side, rows, blank, repeated, others, unique in (
        ("A", keys_a, a.index.tolist(), blank_a, repeated_a, set_repeated_b, unique_a),
        ("B", keys_b, b.index.tolist(), blank_b, repeated_b, set_repeated_a, unique_b),
    ):
        other = "B" if side == "A" else "A"
        for key, row, is_empty, is_repeated in zip(
            keys_side.tolist(), rows, blank.tolist(), repeated.tolist(), strict=True
        ):
            pair = (row, None) if side == "A" else (None, row)
            if is_empty:
                records.append(("", INVALID_KEY, *pair, f"Chave vazia ou incompleta em {side}"))
            elif is_repeated:
                records.append((key, DUPLICATED, *pair, f"Chave repetida em {side}"))
            elif key in others:
                records.append(
                    (key, UNRELIABLE, *pair, f"A chave aparece mais de uma vez em {other}")
                )
            else:
                unique[key] = row
    context.check()

    shared = [key for key in unique_a if key in unique_b]
    only_a = [key for key in unique_a if key not in unique_b]
    only_b = [key for key in unique_b if key not in unique_a]
    differences, changed = _compare_fields(
        a, b, shared, unique_a, unique_b, columns, options, context
    )
    records += [
        (
            key,
            CHANGED if key in changed else EQUAL,
            unique_a[key],
            unique_b[key],
            amount(changed[key], "campo diferente", "campos diferentes") if key in changed else "",
        )
        for key in shared
    ]

    loose_a = {_loose_key(key) for key in only_a}
    loose_b = {_loose_key(key) for key in only_b}
    for key in only_a:
        near = _loose_key(key) in loose_b
        records.append(
            (
                key,
                UNRELIABLE if near else MISSING,
                unique_a[key],
                None,
                "Há chave parecida em B (zeros, pontuação ou maiúsculas)" if near else "",
            )
        )
    for key in only_b:
        near = _loose_key(key) in loose_a
        records.append(
            (
                key,
                UNRELIABLE if near else NEW,
                None,
                unique_b[key],
                "Há chave parecida em A (zeros, pontuação ou maiúsculas)" if near else "",
            )
        )

    index = pd.RangeIndex(len(records))
    names = ["key", "status", "row_a", "row_b", "reason"]
    data = list(zip(*records, strict=True)) if records else [[] for _ in names]
    table = pd.DataFrame({n: object_series(v, index) for n, v in zip(names, data, strict=True)})
    found = table["status"].value_counts()
    counts = {status: int(found.get(status, 0)) for status in STATUSES}
    return Comparison(table, differences, counts, len(a), len(b), keys, columns)


def _compare_fields(
    a: pd.DataFrame,
    b: pd.DataFrame,
    shared: list[str],
    unique_a: dict[str, Any],
    unique_b: dict[str, Any],
    columns: list[tuple[str, str]],
    options: CompareOptions,
    context: TaskContext,
) -> tuple[pd.DataFrame, dict[str, int]]:
    normalize = _normalizer(options)
    rows_a = [unique_a[key] for key in shared]
    rows_b = [unique_b[key] for key in shared]
    left, right = a.loc[rows_a], b.loc[rows_b]
    found: list[tuple] = []
    changed: dict[str, int] = {}
    for position, (name_a, name_b) in enumerate(columns):
        context.progress(position, len(columns), f"Comparando {name_a}")
        old, new = left[name_a].tolist(), right[name_b].tolist()
        for key, row_a, row_b, before, after, x, y in zip(
            shared,
            rows_a,
            rows_b,
            old,
            new,
            _map_distinct(old, normalize),
            _map_distinct(new, normalize),
            strict=True,
        ):
            if x == y or (options.tolerance and _within_tolerance(before, after, options)):
                continue
            found.append((key, row_a, row_b, name_a, name_b, before, after))
            changed[key] = changed.get(key, 0) + 1
    names = ["key", "row_a", "row_b", "column_a", "column_b", "before", "after"]
    index = pd.RangeIndex(len(found))
    data = list(zip(*found, strict=True)) if found else [[] for _ in names]
    table = pd.DataFrame({n: object_series(v, index) for n, v in zip(names, data, strict=True)})
    return table, changed
