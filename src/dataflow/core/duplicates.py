"""Identificação de duplicados por linha inteira ou por combinação de colunas."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .values import blank_mask, collapse_spaces, comparable, is_blank

NORMALIZATIONS = {
    "exact": "Valor exato",
    "loose": "Ignorar maiúsculas e espaços extras",
}
KEEP = {
    "first": "Manter o primeiro",
    "last": "Manter o último",
    "complete": "Manter o mais completo",
}


@dataclass
class DuplicateReport:
    """``groups`` traz só os registros envolvidos: origem → número do grupo."""

    groups: pd.Series
    group_count: int
    record_count: int
    surplus_count: int
    blank_key_count: int


def _codes(series: pd.Series, normalize: str) -> np.ndarray:
    keys = [None if is_blank(v) else comparable(v) for v in series.array]
    if normalize == "loose":
        keys = [None if k is None else collapse_spaces(k).casefold() for k in keys]
    return pd.factorize(np.array(keys, dtype=object))[0]


def find_duplicates(
    df: pd.DataFrame, columns: list[str] | None = None, normalize: str = "exact"
) -> DuplicateReport:
    """Sem ``columns`` compara a linha inteira.

    Com colunas de chave, registro com qualquer parte vazia fica fora da análise: dois
    cadastros sem CPF não são a mesma pessoa. Na linha inteira, vazios se equivalem, e
    só linhas totalmente vazias são desconsideradas.
    """
    names = columns or list(df.columns)
    if df.empty or not names:
        return DuplicateReport(pd.Series(dtype="int64"), 0, 0, 0, 0)
    codes = pd.DataFrame({i: _codes(df[name], normalize) for i, name in enumerate(names)})
    blank = (codes == -1).any(axis=1) if columns else (codes == -1).all(axis=1)
    usable = codes[~blank]
    repeated = usable[usable.duplicated(keep=False)]
    if repeated.empty:
        return DuplicateReport(pd.Series(dtype="int64"), 0, 0, 0, int(blank.sum()))
    numbers = repeated.groupby(list(repeated.columns), sort=False).ngroup() + 1
    groups = pd.Series(numbers.to_numpy(), index=df.index[numbers.index.to_numpy()], dtype="int64")
    count = int(groups.max())
    return DuplicateReport(groups, count, len(groups), len(groups) - count, int(blank.sum()))


def surplus_rows(df: pd.DataFrame, report: DuplicateReport, keep: str) -> pd.Index:
    """Registros a remover de cada grupo; em empate de completude vence o primeiro."""
    groups = report.groups
    if keep in ("first", "last"):
        return groups.index[groups.duplicated(keep=keep)]
    involved = df.loc[groups.index]
    filled = np.zeros(len(involved), dtype="int64")
    for name in involved.columns:
        filled += ~blank_mask(involved[name])
    ranking = pd.DataFrame({"group": groups.to_numpy(), "filled": filled})
    best = ranking.groupby("group", sort=False)["filled"].idxmax()
    losers = np.ones(len(ranking), dtype=bool)
    losers[best.to_numpy()] = False
    return groups.index[losers]
