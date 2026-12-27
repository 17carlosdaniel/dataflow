"""Geração de arquivos .sql para SQLite e PostgreSQL. Nada é executado aqui."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from ..core.project import write_atomic
from ..core.tasks import TaskContext
from ..core.values import format_value, make_issues
from ..io.common import FileError, describe_os_error
from ..io.writers import ExportResult, _check_target
from .base import Database
from .migration import ColumnMap, convert_rows
from .postgres import _MAX_IDENTIFIER
from .schema import ColumnInfo, DatabaseError, TableInfo, check_create_type, parse_declared_type

DIALECTS = {"sqlite": "SQLite", "postgresql": "PostgreSQL"}


class ScriptRejectedError(FileError):
    """Há valores que o script não representaria com fidelidade."""

    def __init__(self, issues: pd.DataFrame) -> None:
        first = issues.iloc[0]
        super().__init__(
            f"{len(issues)} valores não cabem nos tipos escolhidos. Primeiro caso: registro "
            f"{first['row']}, coluna “{first['column']}”: {first['reason']}. Nada foi gravado."
        )
        self.issues = issues


class _ScriptDialect(Database):
    """Reaproveita citação de identificadores e CREATE TABLE sem abrir conexão."""

    def __init__(self, kind: str) -> None:
        self.kind = kind

    def quote(self, name: str) -> str:
        if self.kind == "postgresql" and len(name.encode()) > _MAX_IDENTIFIER:
            raise DatabaseError(f"“{name}” passa de {_MAX_IDENTIFIER} bytes, limite do PostgreSQL.")
        return super().quote(name)


@dataclass
class ScriptOptions:
    dialect: str
    table: str
    columns: list[ColumnMap]
    schema: str = ""
    primary_key: list[str] = field(default_factory=list)
    uniques: list[list[str]] = field(default_factory=list)
    include_create: bool = True
    include_insert: bool = True
    batch_size: int = 500


def literal(value: Any, dialect: str) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        if dialect == "sqlite":
            return "1" if value else "0"
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, Decimal)):
        return format_value(value)
    if isinstance(value, dt.date):
        return f"'{format_value(value)}'"
    # Com standard_conforming_strings, a aspa simples é o único caractere a escapar.
    return "'" + str(value).replace("'", "''") + "'"


def export_sql(
    df: pd.DataFrame,
    path: Path,
    options: ScriptOptions,
    protected: Iterable[Path] = (),
    context: TaskContext | None = None,
) -> ExportResult:
    context = context or TaskContext()
    if options.dialect not in DIALECTS:
        raise FileError(f"Dialeto não suportado: {options.dialect}")
    if not options.columns or not options.table.strip():
        raise FileError("Informe a tabela e ao menos uma coluna.")
    if not (options.include_create or options.include_insert):
        raise FileError("Inclua CREATE TABLE, INSERT ou ambos.")
    sqlite = options.dialect == "sqlite"
    dialect = _ScriptDialect(options.dialect)
    schema = "" if sqlite else options.schema
    try:
        info = TableInfo(
            schema,
            options.table,
            [
                ColumnInfo(c.target, c.type, parse_declared_type(check_create_type(c.type), sqlite))
                for c in options.columns
            ],
        )
        create = dialect.create_table_sql(
            schema,
            options.table,
            [
                (c.target, c.type, c.nullable and c.target not in options.primary_key)
                for c in options.columns
            ],
            options.primary_key,
            options.uniques,
        )
        names = ", ".join(dialect.quote(c.target) for c in options.columns)
        target = dialect.qualified(schema, options.table)
    except DatabaseError as error:
        raise FileError(str(error)) from error

    rows: list[tuple] = []
    if options.include_insert:
        rows, problems = convert_rows(df, options.columns, info, sqlite)
        if problems:
            raise ScriptRejectedError(make_issues(problems))

    def write(temporary: Path) -> None:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(f"-- Gerado pelo DataFlow · {DIALECTS[options.dialect]}\n")
            stream.write(f"-- {len(rows)} registros\n\n")
            if not sqlite:
                stream.write("SET client_encoding = 'UTF8';\n")
                stream.write("SET standard_conforming_strings = on;\n\n")
            stream.write("BEGIN;\n\n")
            if options.include_create:
                stream.write(create + ";\n\n")
            size = max(options.batch_size, 1)
            for start in range(0, len(rows), size):
                context.progress(start, len(rows), f"{start:n} de {len(rows):n} registros")
                values = ",\n".join(
                    "    (" + ", ".join(literal(v, options.dialect) for v in row) + ")"
                    for row in rows[start : start + size]
                )
                stream.write(f"INSERT INTO {target} ({names}) VALUES\n{values};\n\n")
            stream.write("COMMIT;\n")

    _check_target(path, protected)
    try:
        write_atomic(path, write)
    except OSError as error:
        raise FileError(describe_os_error(error, path)) from error
    return ExportResult(path, len(rows))
