"""Regras comuns à leitura de arquivos."""

from __future__ import annotations

import errno
from collections.abc import Iterable, Sequence
from typing import Any

import pandas as pd

from ..core.values import frame_from_columns


class FileError(Exception):
    """Problema de leitura ou gravação já descrito para o usuário."""


def describe_os_error(error: OSError, path: Any) -> str:
    if isinstance(error, FileNotFoundError):
        return f"Arquivo ou pasta não encontrado: {path}"
    if isinstance(error, PermissionError):
        return f"Sem permissão para acessar {path}. O arquivo pode estar aberto em outro programa."
    if error.errno == errno.ENOSPC:
        return f"Espaço insuficiente no disco para gravar {path}"
    if error.errno in (errno.EINVAL, errno.ENAMETOOLONG):
        return f"Caminho ou nome de arquivo inválido: {path}"
    return f"Falha ao acessar {path}: {error.strerror or type(error).__name__}"


def unique_headers(raw: Sequence[Any]) -> tuple[list[str], list[str]]:
    """Garante nomes únicos e devolve avisos sobre cada cabeçalho ajustado."""
    names: list[str] = []
    notes: list[str] = []
    taken = {str(value).strip() for value in raw if value is not None}
    for position, value in enumerate(raw, start=1):
        name = "" if value is None else " ".join(str(value).split())
        if not name:
            name = f"coluna_{position}"
            notes.append(f"Cabeçalho vazio na posição {position} recebeu o nome “{name}”.")
        if name in names:
            suffix = 2
            while f"{name}_{suffix}" in names or f"{name}_{suffix}" in taken:
                suffix += 1
            notes.append(
                f"Cabeçalho duplicado “{name}” na posição {position} virou “{name}_{suffix}”."
            )
            name = f"{name}_{suffix}"
        names.append(name)
    return names, notes


def build_frame(
    names: list[str],
    rows: list[Sequence[Any]],
    row_numbers: list[int],
    columns: Iterable[str] | None = None,
) -> pd.DataFrame:
    """O índice é a posição na origem e acompanha o registro para sempre."""
    index = pd.Index(row_numbers, dtype="int64")
    data = (
        dict(zip(names, zip(*rows, strict=True), strict=True))
        if rows
        else {name: [] for name in names}
    )
    if columns is not None:
        wanted = list(columns)
        missing = [name for name in wanted if name not in data]
        if missing:
            raise FileError(f"Coluna não encontrada no arquivo: {missing[0]}")
        data = {name: data[name] for name in names if name in set(wanted)}
    return frame_from_columns(data, index)
