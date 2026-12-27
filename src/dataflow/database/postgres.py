"""PostgreSQL com Psycopg 3."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.datetime import DateLoader, TimestampLoader, TimestamptzLoader
from psycopg.types.string import TextLoader

from .base import Database
from .schema import ColumnInfo, DatabaseError, ForeignKey, TableInfo, parse_declared_type

SSL_MODES = {
    "prefer": "Preferir TLS",
    "require": "Exigir TLS",
    "verify-ca": "Exigir TLS e verificar autoridade",
    "verify-full": "Exigir TLS e verificar servidor",
    "disable": "Sem TLS (somente rede local)",
}
_MAX_IDENTIFIER = 63
# A biblioteca do PostgreSQL descreve falhas de conexão em inglês.
_CONNECTION_FAILURES = {
    "refused": "o servidor recusou a conexão. Confira se ele está ativo e se a porta está certa",
    "could not translate host name": "servidor não encontrado. Confira o nome do host",
    "failed to resolve host": "servidor não encontrado. Confira o nome do host",
    "timeout expired": "o servidor não respondeu em 10 segundos",
    "password authentication failed": "usuário ou senha recusados",
    r'database ".*" does not exist': "o banco não existe",
    "no password supplied": "o servidor exige senha",
    "server does not support SSL": "o servidor não aceita TLS",
}


def _or_text(loader: type[psycopg.adapt.Loader]) -> type[psycopg.adapt.Loader]:
    """Datas que o Python não representa, como infinity e antes de Cristo, ficam como texto."""

    class Loader(loader):
        def load(self, data: Any) -> Any:
            try:
                return super().load(data)
            except psycopg.DataError:
                return bytes(data).decode()

    return Loader


_LOADERS = {
    "date": _or_text(DateLoader),
    "timestamp": _or_text(TimestampLoader),
    "timestamptz": _or_text(TimestamptzLoader),
    # Convertidos, perderiam informação: casas decimais em JSON, meses em intervalos, 24:00.
    **dict.fromkeys(("json", "jsonb", "interval", "time", "timetz"), TextLoader),
}


@dataclass
class PostgresSettings:
    """Dados de conexão. A senha só existe em memória e não aparece em repr."""

    host: str = "localhost"
    port: int = 5432
    database: str = ""
    user: str = ""
    password: str = field(default="", repr=False)
    sslmode: str = "prefer"

    def explain_connection(self, error: psycopg.Error) -> str:
        text = str(error)
        for found, message in _CONNECTION_FAILURES.items():
            if re.search(found, text):
                return f"PostgreSQL em {self.host}:{self.port}: {message}."
        return self.explain(error)

    def explain(self, error: psycopg.Error) -> str:
        text = (error.diag.message_primary if error.diag else None) or str(error).strip()
        if error.diag and error.diag.message_detail:
            text += f" ({error.diag.message_detail})"
        return "PostgreSQL: " + (text.replace(self.password, "•••") if self.password else text)


class PostgresDatabase(Database):
    kind = "postgresql"
    placeholder = "%s"

    def __init__(self, settings: PostgresSettings, read_only: bool = True) -> None:
        self.settings = settings
        try:
            self._connection = psycopg.connect(
                host=settings.host,
                port=settings.port,
                dbname=settings.database,
                user=settings.user,
                password=settings.password or None,
                sslmode=settings.sslmode,
                connect_timeout=10,
                application_name="DataFlow",
            )
            self._connection.read_only = read_only
            for name, loader in _LOADERS.items():
                self._connection.adapters.register_loader(name, loader)
        except psycopg.Error as error:
            raise DatabaseError(settings.explain_connection(error)) from error

    @property
    def description(self) -> str:
        s = self.settings
        return f"PostgreSQL · {s.database} em {s.host}:{s.port}"

    def quote(self, name: str) -> str:
        if len(name.encode()) > _MAX_IDENTIFIER:
            raise DatabaseError(
                f"“{name}” passa de {_MAX_IDENTIFIER} bytes e o PostgreSQL cortaria o nome."
            )
        # O Psycopg lê % como marcador de parâmetro mesmo dentro de um identificador.
        return super().quote(name).replace("%", "%%")

    def execute(self, query: str, params: Sequence[Any] = ()) -> psycopg.Cursor:
        try:
            return self._connection.execute(query, params)
        except psycopg.Error as error:
            raise DatabaseError(self.settings.explain(error)) from error

    def execute_many(self, query: str, rows: Sequence[Sequence[Any]]) -> None:
        try:
            with self._connection.cursor() as cursor:
                cursor.executemany(query, rows)
        except psycopg.Error as error:
            raise DatabaseError(self.settings.explain(error)) from error

    def begin(self) -> None:
        # O Psycopg abre a transação no primeiro comando; aqui só se encerra a de leitura.
        self.rollback()

    def commit(self) -> None:
        try:
            self._connection.commit()
        except psycopg.Error as error:
            raise DatabaseError(self.settings.explain(error)) from error

    def rollback(self) -> None:
        try:
            self._connection.rollback()
        except psycopg.Error as error:
            raise DatabaseError(self.settings.explain(error)) from error

    def close(self) -> None:
        self._connection.close()

    def import_value(self, value: Any) -> Any:
        if value is None or isinstance(value, (str, int, Decimal, dt.date)):
            return value
        if isinstance(value, float):
            return Decimal(repr(value))
        if isinstance(value, (bytes, memoryview)):
            return bytes(value).hex()
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, default=str)
        return str(value)

    def server_version(self) -> str:
        return self.execute("SHOW server_version").fetchone()[0]

    def list_schemas(self) -> list[str]:
        rows = self.execute(
            "SELECT nspname FROM pg_namespace WHERE nspname !~ '^pg_' "
            "AND nspname <> 'information_schema' AND has_schema_privilege(nspname, 'USAGE') "
            "ORDER BY nspname"
        )
        return [name for (name,) in rows]

    def list_tables(self, schema: str) -> list[str]:
        """Somente tabelas e visões que o usuário conectado pode ler."""
        rows = self.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm') "
            "AND has_table_privilege(c.oid, 'SELECT') ORDER BY c.relname",
            [schema],
        )
        return [name for (name,) in rows]

    def missing_privileges(self, schema: str, table: str | None, needed: list[str]) -> list[str]:
        if table is None:
            allowed = self.execute(
                "SELECT has_schema_privilege(%s, 'CREATE')", [schema]
            ).fetchone()[0]
            return [] if allowed else ["CREATE"]
        # quote() duplica %, necessário em comandos mas não num valor de parâmetro.
        name = self.qualified(schema, table).replace("%%", "%")
        return [
            privilege
            for privilege in needed
            if not self.execute("SELECT has_table_privilege(%s, %s)", [name, privilege]).fetchone()[
                0
            ]
        ]

    def table_info(self, schema: str, table: str) -> TableInfo | None:
        found = self.execute(
            "SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s AND c.relkind IN ('r', 'p', 'v', 'm')",
            [schema, table],
        ).fetchone()
        if not found:
            return None
        oid = found[0]
        columns = []
        names: dict[int, str] = {}
        for number, name, declared, not_null, has_default, identity, generated in self.execute(
            "SELECT attnum, attname, format_type(atttypid, atttypmod), attnotnull, atthasdef, "
            "attidentity::text, attgenerated::text FROM pg_attribute "
            "WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped ORDER BY attnum",
            [oid],
        ).fetchall():
            names[number] = name
            columns.append(
                ColumnInfo(
                    name,
                    declared,
                    parse_declared_type(declared, sqlite=False),
                    nullable=not not_null,
                    has_default=has_default or bool(identity),
                    generated=bool(generated) or identity == "a",
                )
            )
        info = TableInfo(schema, table, columns)
        for kind, key, parent, parent_key in self.execute(
            "SELECT contype::text, conkey, confrelid, confkey FROM pg_constraint "
            "WHERE conrelid = %s",
            [oid],
        ).fetchall():
            if kind == "p":
                info.primary_key = [names[n] for n in key]
            elif kind == "u":
                info.uniques.append([names[n] for n in key])
            elif kind == "c":
                info.has_checks = True
            elif kind == "f":
                parent_schema, parent_table = self.execute(
                    "SELECT n.nspname, c.relname FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.oid = %s",
                    [parent],
                ).fetchone()
                parent_names = dict(
                    self.execute(
                        "SELECT attnum, attname FROM pg_attribute WHERE attrelid = %s", [parent]
                    ).fetchall()
                )
                info.foreign_keys.append(
                    ForeignKey(
                        [names[n] for n in key],
                        parent_schema,
                        parent_table,
                        [parent_names[n] for n in parent_key],
                    )
                )
        info.triggers = [
            name
            for (name,) in self.execute(
                "SELECT tgname FROM pg_trigger WHERE tgrelid = %s AND NOT tgisinternal", [oid]
            ).fetchall()
        ]
        return info
