"""SQLite pelo módulo padrão ``sqlite3``."""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..core.project import ImportedData
from ..core.tasks import TaskContext
from ..core.values import format_value
from .base import Database
from .schema import ColumnInfo, DatabaseError, ForeignKey, TableInfo, parse_declared_type


def _explain(error: sqlite3.Error) -> str:
    text = str(error)
    if "locked" in text:
        return "O banco está em uso por outro programa. Feche-o e tente de novo."
    if "not a database" in text or "malformed" in text:
        return "O arquivo não é um banco SQLite válido."
    if "readonly" in text:
        return "O banco está aberto somente para leitura."
    if "unable to open" in text:
        return "Não foi possível abrir o arquivo do banco."
    return f"SQLite: {text}"


class SqliteDatabase(Database):
    kind = "sqlite"

    def __init__(self, path: Path, read_only: bool = True) -> None:
        """Somente leitura por padrão. Nesse modo, um arquivo inexistente não é criado:
        a conexão fica vazia, em memória, para simular uma migração que o criaria."""
        self.path = Path(path)
        self.exists = self.path.exists()
        if read_only and not self.exists:
            target = "file::memory:"
        else:
            mode = "ro" if read_only else "rwc"
            target = f"{self.path.resolve().as_uri()}?mode={mode}"
        try:
            # check_same_thread: a conexão é usada por uma tarefa de cada vez, nunca em paralelo.
            self._connection = sqlite3.connect(
                target, uri=True, isolation_level=None, timeout=5, check_same_thread=False
            )
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.Error as error:
            raise DatabaseError(_explain(error)) from error

    @property
    def description(self) -> str:
        return f"SQLite · {self.path.name}" + ("" if self.exists else " (novo arquivo)")

    def execute(self, query: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        try:
            return self._connection.execute(query, params)
        except sqlite3.Error as error:
            raise DatabaseError(_explain(error)) from error

    def execute_many(self, query: str, rows: Sequence[Sequence[Any]]) -> None:
        try:
            self._connection.executemany(query, rows)
        except sqlite3.Error as error:
            raise DatabaseError(_explain(error)) from error

    def begin(self) -> None:
        self.execute("BEGIN IMMEDIATE")
        # Permite referências entre registros da própria carga; a checagem ocorre no COMMIT.
        self.execute("PRAGMA defer_foreign_keys = ON")

    def commit(self) -> None:
        self.execute("COMMIT")

    def rollback(self) -> None:
        if self._connection.in_transaction:
            self.execute("ROLLBACK")

    def close(self) -> None:
        self._connection.close()

    def bind(self, value: Any) -> Any:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (Decimal, dt.date)):
            return format_value(value)
        return value

    def canonical(self, value: Any) -> str | None:
        return super().canonical(self.bind(value) if not isinstance(value, Decimal) else value)

    def import_value(self, value: Any) -> Any:
        if isinstance(value, float):
            return Decimal(repr(value))
        return value.hex() if isinstance(value, bytes) else value

    def list_tables(self) -> list[str]:
        rows = self.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') "
            "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
        )
        return [name for (name,) in rows]

    def table_info(self, schema: str, table: str) -> TableInfo | None:
        found = self.execute(
            "SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'view') "
            "AND lower(name) = lower(?)",
            [table],
        ).fetchone()
        if not found:
            return None
        name, definition = found
        quoted = self.quote(name)
        details = self.execute(f"PRAGMA table_xinfo({quoted})").fetchall()
        key = [row[1] for row in sorted((r for r in details if r[5]), key=lambda r: r[5])]
        columns = []
        for _, column, declared, not_null, default, position, hidden in details:
            alias = position and len(key) == 1 and declared.upper() == "INTEGER"
            columns.append(
                ColumnInfo(
                    column,
                    declared,
                    parse_declared_type(declared, sqlite=True),
                    nullable=bool(alias) or not (not_null or position),
                    has_default=default is not None or bool(alias),
                    generated=hidden in (2, 3),
                )
            )
        uniques = []
        for index in self.execute(f"PRAGMA index_list({quoted})").fetchall():
            _, index_name, unique, origin, partial = index[:5]
            if unique and origin != "pk" and not partial:
                parts = self.execute(f"PRAGMA index_info({self.quote(index_name)})").fetchall()
                if all(part[2] for part in parts):
                    uniques.append([part[2] for part in parts])
        foreign: dict[int, ForeignKey] = {}
        for row in self.execute(f"PRAGMA foreign_key_list({quoted})").fetchall():
            number, _, parent, source, target = row[:5]
            link = foreign.setdefault(number, ForeignKey([], "", parent, []))
            link.columns.append(source)
            if target:
                link.target_columns.append(target)
        for link in foreign.values():
            if not link.target_columns:
                parent_info = self.table_info("", link.table) if link.table != name else None
                link.target_columns = parent_info.primary_key if parent_info else key
        triggers = self.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND lower(tbl_name) = lower(?)",
            [name],
        ).fetchall()
        return TableInfo(
            "",
            name,
            columns,
            key,
            uniques,
            list(foreign.values()),
            [t for (t,) in triggers],
            bool(re.search(r"\bCHECK\s*\(", definition or "", re.IGNORECASE)),
        )

    def read_table(
        self, schema: str, table: str, limit: int | None = None, context: TaskContext | None = None
    ) -> ImportedData:
        try:
            data = super().read_table(schema, table, limit, context)
        except sqlite3.Error as error:
            raise DatabaseError(_explain(error)) from error
        data.source |= {"path": str(self.path)}
        return data
