"""Operações comuns aos bancos. Cada driver implementa só o que é diferente."""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from typing import Any

import pandas as pd

from ..core.project import ImportedData
from ..core.tasks import TaskContext
from ..core.values import comparable, frame_from_columns
from .schema import DatabaseError, TableInfo, check_create_type

_LOOKUP_BATCH = 200


class Database:
    kind = ""
    placeholder = "?"

    # --- implementados por driver ---

    def execute(self, query: str, params: Sequence[Any] = ()) -> Any:
        raise NotImplementedError

    def execute_many(self, query: str, rows: Sequence[Sequence[Any]]) -> None:
        raise NotImplementedError

    def begin(self) -> None:
        raise NotImplementedError

    def commit(self) -> None:
        raise NotImplementedError

    def rollback(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def table_info(self, schema: str, table: str) -> TableInfo | None:
        raise NotImplementedError

    def bind(self, value: Any) -> Any:
        """Adapta um valor já convertido ao que o driver aceita."""
        return value

    def import_value(self, value: Any) -> Any:
        raise NotImplementedError

    # --- comuns ---

    def quote(self, name: str) -> str:
        if not name or "\x00" in name:
            raise DatabaseError("Nome de tabela ou coluna inválido.")
        return '"' + name.replace('"', '""') + '"'

    def qualified(self, schema: str, table: str) -> str:
        return f"{self.quote(schema)}.{self.quote(table)}" if schema else self.quote(table)

    def canonical(self, value: Any) -> str | None:
        """Forma comparável de um valor lido ou enviado, para conferir a gravação."""
        if value is None:
            return None
        if isinstance(value, dt.datetime) and value.tzinfo:
            value = value.astimezone(dt.UTC)
        return comparable(value)

    def count(self, schema: str, table: str) -> int:
        return self.execute(f"SELECT count(*) FROM {self.qualified(schema, table)}").fetchone()[0]

    def fetch_by_key(
        self,
        info: TableInfo,
        key: list[str],
        values: list[tuple],
        columns: list[str],
        context: TaskContext,
    ) -> Iterator[tuple]:
        """Lê ``columns`` dos registros cujas chaves estão em ``values`` (já adaptados)."""
        names = ", ".join(self.quote(c) for c in columns)
        base = f"SELECT {names} FROM {self.qualified(info.schema, info.name)}"
        condition = " AND ".join(f"{self.quote(c)} = {self.placeholder}" for c in key)
        for start in range(0, len(values), _LOOKUP_BATCH):
            context.check()
            batch = values[start : start + _LOOKUP_BATCH]
            if len(key) == 1:
                marks = ", ".join([self.placeholder] * len(batch))
                query = f"{base} WHERE {self.quote(key[0])} IN ({marks})"
            else:
                query = f"{base} WHERE " + " OR ".join([f"({condition})"] * len(batch))
            yield from self.execute(query, [v for item in batch for v in item]).fetchall()

    def existing_keys(
        self, info: TableInfo, key: list[str], values: Iterable[tuple], context: TaskContext
    ) -> Counter:
        """Quantas vezes cada chave procurada já aparece na tabela."""
        wanted = {tuple(self.canonical(v) for v in item): item for item in values}
        if not wanted:
            return Counter()
        if self.count(info.schema, info.name) <= 5 * len(wanted):
            names = ", ".join(self.quote(c) for c in key)
            found = self.execute(f"SELECT {names} FROM {self.qualified(info.schema, info.name)}")
        else:
            bound = [tuple(self.bind(v) for v in item) for item in wanted.values()]
            found = self.fetch_by_key(info, key, bound, key, context)
        keys = (tuple(self.canonical(v) for v in row) for row in found)
        return Counter(item for item in keys if item in wanted)

    def create_table_sql(
        self,
        schema: str,
        table: str,
        columns: list[tuple[str, str, bool]],
        primary_key: Sequence[str] = (),
        uniques: Sequence[Sequence[str]] = (),
    ) -> str:
        """``columns``: nome, tipo e se aceita nulo."""
        names = [name for name, _, _ in columns]
        folded = [name.casefold() if self.kind == "sqlite" else name for name in names]
        if len(set(folded)) != len(folded):
            raise DatabaseError("Há colunas de destino repetidas.")
        lines = [
            f"    {self.quote(name)} {check_create_type(kind)}{'' if nullable else ' NOT NULL'}"
            for name, kind, nullable in columns
        ]
        for label, group in [("PRIMARY KEY", primary_key), *(("UNIQUE", u) for u in uniques)]:
            if group:
                unknown = [c for c in group if c not in names]
                if unknown:
                    raise DatabaseError(f"Coluna de restrição não existe: {unknown[0]}")
                lines.append(f"    {label} ({', '.join(self.quote(c) for c in group)})")
        body = ",\n".join(lines)
        return f"CREATE TABLE {self.qualified(schema, table)} (\n{body}\n)"

    def read_table(
        self, schema: str, table: str, limit: int | None = None, context: TaskContext | None = None
    ) -> ImportedData:
        context = context or TaskContext()
        info = self.table_info(schema, table)
        if info is None:
            raise DatabaseError(f"A tabela “{table}” não existe.")
        query = f"SELECT * FROM {self.qualified(schema, table)}"
        if limit is not None:
            query += f" LIMIT {int(limit) + 1}"
        total = 0 if limit is not None else self.count(schema, table)
        cursor = self.execute(query)
        names = [column[0] for column in cursor.description]
        rows: list[tuple] = []
        while block := cursor.fetchmany(5000):
            rows += [tuple(self.import_value(v) for v in row) for row in block]
            context.progress(len(rows), total, f"{len(rows):n} registros lidos")
        truncated = limit is not None and len(rows) > limit
        rows = rows[:limit] if limit is not None else rows
        data = (
            dict(zip(names, zip(*rows, strict=True), strict=True))
            if rows
            else {n: [] for n in names}
        )
        df = frame_from_columns(data, pd.RangeIndex(1, len(rows) + 1))
        return ImportedData(
            table, df, {"kind": self.kind, "schema": schema, "table": table}, truncated=truncated
        )
