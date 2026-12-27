import datetime as dt
import hashlib
import os
import sqlite3
from dataclasses import replace
from decimal import Decimal

import pandas as pd
import pytest

from dataflow.core.tasks import TaskContext
from dataflow.core.values import frame_from_columns
from dataflow.database import migration
from dataflow.database.migration import ColumnMap, MigrationPlan, execute, simulate
from dataflow.database.postgres import PostgresDatabase, PostgresSettings
from dataflow.database.schema import (
    DatabaseError,
    check_create_type,
    convert_cell,
    parse_declared_type,
    suggest_type,
)
from dataflow.database.sql_script import ScriptOptions, ScriptRejectedError, export_sql
from dataflow.database.sqlite import SqliteDatabase
from dataflow.io.common import FileError


def frame(**columns):
    size = len(next(iter(columns.values())))
    return frame_from_columns(columns, pd.RangeIndex(2, size + 2))


@pytest.fixture
def path(tmp_path):
    file = tmp_path / "destino.db"
    connection = sqlite3.connect(file)
    connection.executescript("""
        CREATE TABLE estados (uf TEXT PRIMARY KEY);
        INSERT INTO estados VALUES ('SP'), ('RJ');
        CREATE TABLE clientes (
            codigo TEXT PRIMARY KEY, nome VARCHAR(20) NOT NULL, email TEXT UNIQUE,
            uf TEXT REFERENCES estados(uf), saldo NUMERIC(10,2), cadastro DATE
        );
        INSERT INTO clientes VALUES ('000001', 'Antigo', 'a@x.com', 'SP', 10.5, '2020-01-01');
    """)
    connection.close()
    return file


def fingerprint(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def rows(file, query):
    connection = sqlite3.connect(file)
    try:
        return connection.execute(query).fetchall()
    finally:
        connection.close()


def opener(file):
    return lambda read_only: SqliteDatabase(file, read_only)


def plan(mode="insert", table="clientes", columns=("codigo", "nome"), **options):
    maps = [c if isinstance(c, ColumnMap) else ColumnMap(c, c) for c in columns]
    return MigrationPlan("", table, mode, maps, **options)


def run_simulation(file, df, chosen):
    db = SqliteDatabase(file)
    try:
        return simulate(db, df, chosen)
    finally:
        db.close()


# --- conversão para o destino ---


@pytest.mark.parametrize(
    "value,declared,expected",
    [
        ("000123", "INTEGER", None),
        ("000123", "TEXT", "000123"),
        ("abc", "VARCHAR(2)", None),
        (Decimal("1.234"), "NUMERIC(10,2)", None),
        (Decimal("1.230"), "NUMERIC(10,2)", Decimal("1.230")),
        (Decimal("123456789"), "NUMERIC(10,2)", None),
        ("1.250,90", "NUMERIC(10,2)", None),
        ("", "DATE", None),
        ("31/12/2025", "DATE", None),
        ("2025-12-31", "DATE", dt.date(2025, 12, 31)),
        (dt.datetime(2025, 1, 1, 8), "DATE", None),
        (Decimal("1.5"), "INTEGER", None),
        (2**31, "INTEGER", None),
        (2**31, "BIGINT", 2**31),
        ("sim", "BOOLEAN", None),
        (False, "BOOLEAN", False),
    ],
)
def test_lossy_conversions_are_rejected(value, declared, expected):
    outcome = convert_cell(value, parse_declared_type(declared, sqlite=False), "direct", False)
    assert (outcome.value if outcome.problem is None else None) == expected
    assert bool(outcome.problem) is (expected is None)


def test_conversion_rules_and_zones():
    numeric = parse_declared_type("NUMERIC(10,2)", sqlite=False)
    assert convert_cell("1.250,90", numeric, "number_br", False).value == Decimal("1250.90")
    date = parse_declared_type("DATE", sqlite=False)
    assert convert_cell("03/04/2025", date, "date_dmy", False).value == dt.date(2025, 4, 3)
    zoned = parse_declared_type("timestamp with time zone", sqlite=False)
    naive = dt.datetime(2025, 1, 1, 8)
    assert convert_cell(naive, zoned, "direct", False).problem
    assert convert_cell(naive, zoned, "local_zone", False).value.tzinfo


def test_sqlite_numeric_precision_limit():
    numeric = parse_declared_type("NUMERIC", sqlite=True)
    assert convert_cell(Decimal("12345678901234567.89"), numeric, "direct", True).problem
    assert not convert_cell(Decimal("1234567890.12"), numeric, "direct", True).problem


def test_only_known_types_can_be_created():
    assert check_create_type("numeric(10, 2)") == "NUMERIC(10,2)"
    for bad in ("TEXT); DROP TABLE x; --", "TEXT DEFAULT 1", ""):
        with pytest.raises(DatabaseError):
            check_create_type(bad)


def test_suggested_types_follow_stored_values():
    df = frame(
        a=["01", "02"],
        b=[1, 2],
        c=[Decimal("1.50"), 3],
        d=[dt.date(2025, 1, 1), None],
        e=[2**40, None],
        f=[True, None],
        g=[dt.date(2025, 1, 1), "31/02/2025"],
    )
    assert [suggest_type(df[c]) for c in df] == [
        "TEXT",
        "INTEGER",
        "NUMERIC(12,2)",
        "DATE",
        "BIGINT",
        "BOOLEAN",
        "TEXT",
    ]


# --- simulação ---


def test_simulation_finds_conflicts_without_touching_destination(path):
    df = frame(
        codigo=["000001", "2", "3", "3", "4", "5", "6", None],
        nome=["x", None, "a", "b", "n" * 21, "ok", "ok", "ok"],
        email=[None, None, None, None, None, "a@x.com", "z@x.com", None],
        uf=["SP", "SP", "SP", "SP", "SP", "SP", "XX", "RJ"],
    )
    before = fingerprint(path)
    result = run_simulation(path, df, plan(columns=("codigo", "nome", "email", "uf")))
    assert fingerprint(path) == before
    found = {(r, c) for r, c in zip(result.issues["row"], result.issues["category"], strict=True)}
    assert found == {
        (2, "Conflito de chave"),
        (3, "Nulo não permitido"),
        (4, "Conflito de chave"),
        (5, "Conflito de chave"),
        (6, "Texto longo"),
        (7, "Conflito de chave"),
        (8, "Referência inexistente"),
        (9, "Nulo não permitido"),
    }
    assert result.valid == 0
    assert not result.can_run(plan(skip_rejected=True))


def test_simulation_blocks_missing_required_and_existing_table(path):
    result = run_simulation(path, frame(codigo=["9"]), plan(columns=("codigo",)))
    assert "nome" in result.blockers[0]
    result = run_simulation(path, frame(codigo=["9"]), plan("create", columns=("codigo",)))
    assert "não será substituída" in result.blockers[0]


def test_simulation_of_new_file_does_not_create_it(tmp_path):
    target = tmp_path / "novo.db"
    result = run_simulation(target, frame(codigo=["9"]), plan("create", "t", ("codigo",)))
    assert result.valid == 1
    assert "CREATE TABLE" in result.operations[0]
    assert not target.exists()


# --- execução ---


def test_create_insert_and_read_back(tmp_path):
    target = tmp_path / "novo.db"
    df = frame(
        codigo=["000123", "7"],
        valor=[Decimal("1250.90"), None],
        data=[dt.date(2025, 12, 31), None],
        ok=[True, False],
        nome=["D'Ávila; --", ""],
    )
    chosen = plan(
        "create",
        'tabela "x"; DROP',
        (
            ColumnMap("codigo", "codigo", "TEXT"),
            ColumnMap("valor", "select", "NUMERIC(10,2)"),
            ColumnMap("data", "data", "DATE"),
            ColumnMap("ok", "ok", "BOOLEAN"),
            ColumnMap("nome", "nome", "TEXT"),
        ),
        key=["codigo"],
    )
    result = execute(opener(target), df, chosen)
    assert result.state == migration.COMMITTED
    assert (result.inserted, result.confirmed, result.destination_count) == (2, 2, 2)
    db = SqliteDatabase(target)
    data = db.read_table("", 'tabela "x"; DROP').df
    db.close()
    assert data["codigo"].tolist() == ["000123", "7"]
    assert data["select"].tolist() == [Decimal("1250.9"), None]
    assert data["data"].tolist() == ["2025-12-31", None]
    assert data["ok"].tolist() == [1, 0]
    assert data["nome"].tolist() == ["D'Ávila; --", ""]


def test_rejected_rows_abort_unless_authorized(path):
    df = frame(codigo=["000001", "2"], nome=["dup", "novo"])
    before = rows(path, "SELECT * FROM clientes")
    result = execute(opener(path), df, plan())
    assert result.state == migration.NOT_STARTED
    assert rows(path, "SELECT * FROM clientes") == before
    result = execute(opener(path), df, plan(skip_rejected=True))
    assert (result.inserted, result.rejected, result.destination_count) == (1, 1, 2)


def test_running_twice_does_not_duplicate(path):
    df = frame(codigo=["2", "3"], nome=["a", "b"])
    assert execute(opener(path), df, plan()).inserted == 2
    again = execute(opener(path), df, plan())
    assert (again.inserted, again.rejected) == (0, 2)
    assert len(rows(path, "SELECT * FROM clientes")) == 3


def test_update_and_upsert(path):
    df = frame(codigo=["000001", "2"], nome=["Atualizado", "Novo"], email=[None, None])
    columns = ("codigo", "nome", "email")
    updated = execute(opener(path), df, plan("update", columns=columns, key=["codigo"]))
    assert (updated.updated, updated.inserted, updated.ignored) == (1, 0, 1)
    assert rows(path, "SELECT nome, email FROM clientes") == [("Atualizado", "a@x.com")]
    upserted = execute(opener(path), df, plan("upsert", columns=columns, key=["codigo"]))
    assert (upserted.updated, upserted.inserted, upserted.destination_count) == (1, 1, 2)
    erased = execute(
        opener(path), df, plan("update", columns=columns, key=["codigo"], keep_when_null=False)
    )
    assert erased.updated == 2
    assert rows(path, "SELECT email FROM clientes WHERE codigo='000001'") == [(None,)]


def test_failure_during_processing_rolls_back(path, monkeypatch):
    original = SqliteDatabase.execute_many
    calls = []

    def failing(self, query, items):
        calls.append(1)
        if len(calls) == 3:
            raise DatabaseError("falha simulada")
        original(self, query, items)

    monkeypatch.setattr(SqliteDatabase, "execute_many", failing)
    df = frame(codigo=[str(i) for i in range(50)], nome=["x"] * 50)
    result = execute(opener(path), df, plan(batch_size=10))
    assert result.state == migration.ROLLED_BACK
    assert (result.inserted, result.confirmed, result.error) == (0, 0, "falha simulada")
    assert len(rows(path, "SELECT * FROM clientes")) == 1

    calls.clear()
    partial = execute(opener(path), df, plan(batch_size=10, atomic=False))
    assert partial.state == migration.PARTIAL
    assert partial.confirmed == 20
    assert len(rows(path, "SELECT * FROM clientes")) == 21


def test_constraint_not_simulated_rolls_back(tmp_path):
    target = tmp_path / "c.db"
    connection = sqlite3.connect(target)
    connection.execute("CREATE TABLE t (n INTEGER CHECK (n < 5))")
    connection.close()
    result = execute(opener(target), frame(n=[1, 9]), plan(table="t", columns=("n",)))
    assert result.state == migration.ROLLED_BACK
    assert "CHECK" in result.error
    assert rows(target, "SELECT count(*) FROM t") == [(0,)]


def test_trigger_that_changes_data_is_caught(tmp_path):
    target = tmp_path / "g.db"
    connection = sqlite3.connect(target)
    connection.executescript("""
        CREATE TABLE t (id TEXT PRIMARY KEY, n TEXT);
        CREATE TRIGGER g AFTER INSERT ON t BEGIN UPDATE t SET n = 'outro' WHERE id = new.id; END;
    """)
    connection.close()
    df = frame(id=["1"], n=["x"])
    assert "gatilhos" in " ".join(
        run_simulation(target, df, plan(table="t", columns=("id", "n"))).warnings
    )
    result = execute(opener(target), df, plan(table="t", columns=("id", "n")))
    assert result.state == migration.ROLLED_BACK
    assert rows(target, "SELECT * FROM t") == []


def test_cancellation_rolls_back_and_removes_new_file(path, tmp_path):
    class CancelMidway(TaskContext):
        def progress(self, done, total=0, message=""):
            if "gravados" in message and done:
                self.cancel()
            super().progress(done, total, message)

    df = frame(codigo=[str(i) for i in range(50)], nome=["x"] * 50)
    result = execute(opener(path), df, plan(batch_size=10), CancelMidway())
    assert (result.state, result.error) == (migration.ROLLED_BACK, "Migração cancelada.")
    assert len(rows(path, "SELECT * FROM clientes")) == 1
    target = tmp_path / "novo.db"
    execute(opener(target), df, plan("create", "t", batch_size=10), CancelMidway())
    assert not target.exists()


def test_self_reference_and_wide_batches(tmp_path):
    target = tmp_path / "s.db"
    connection = sqlite3.connect(target)
    connection.execute("CREATE TABLE t (id TEXT PRIMARY KEY, pai TEXT REFERENCES t(id))")
    connection.close()
    df = frame(id=["1", "2"], pai=["2", None])
    assert execute(opener(target), df, plan(table="t", columns=("id", "pai"))).inserted == 2


def test_not_a_database(tmp_path):
    file = tmp_path / "x.db"
    file.write_text("isto não é um banco " * 100, encoding="utf-8")
    with pytest.raises(DatabaseError, match="não é um banco"):
        SqliteDatabase(file)


# --- script SQL ---


SCRIPT_DATA = {
    "codigo": ["000123", "2"],
    "nome": ['D\'Ávila\n\\ ; -- "x"', ""],
    "obs": [None, "日本"],
    "valor": [Decimal("1250.90"), Decimal("-0.10")],
    "data": [dt.date(2025, 12, 31), None],
    "ok": [True, False],
}
SCRIPT_COLUMNS = [
    ColumnMap("codigo", "codigo"),
    ColumnMap("nome", "nome"),
    ColumnMap("obs", "order"),
    ColumnMap("valor", "valor", "NUMERIC(10,2)"),
    ColumnMap("data", "data", "DATE"),
    ColumnMap("ok", "ok", "BOOLEAN"),
]


def test_sqlite_script_runs_and_preserves_values(tmp_path):
    script = tmp_path / "carga.sql"
    options = ScriptOptions(
        "sqlite",
        "clientes",
        SCRIPT_COLUMNS,
        primary_key=["codigo"],
        uniques=[["nome"]],
        batch_size=1,
    )
    export_sql(frame(**SCRIPT_DATA), script, options)
    text = script.read_text(encoding="utf-8")
    assert "DROP" not in text
    assert text.count("INSERT INTO") == 2
    connection = sqlite3.connect(":memory:")
    connection.executescript(text)
    assert connection.execute("SELECT * FROM clientes").fetchall() == [
        ("000123", SCRIPT_DATA["nome"][0], None, 1250.9, "2025-12-31", 1),
        ("2", "", "日本", -0.1, None, 0),
    ]
    connection.close()


def test_postgres_script_text(tmp_path):
    script = tmp_path / "carga.sql"
    export_sql(
        frame(**SCRIPT_DATA),
        script,
        ScriptOptions("postgresql", "clientes", SCRIPT_COLUMNS, schema="vendas"),
    )
    text = script.read_text(encoding="utf-8")
    assert 'CREATE TABLE "vendas"."clientes"' in text
    assert "standard_conforming_strings = on" in text
    assert "('000123', 'D''Ávila\n\\ ; -- \"x\"', NULL, 1250.90, '2025-12-31', TRUE)" in text


def test_script_refuses_lossy_values(tmp_path):
    script = tmp_path / "carga.sql"
    with pytest.raises(ScriptRejectedError, match="Zeros à esquerda"):
        export_sql(
            frame(c=["007"]), script, ScriptOptions("sqlite", "t", [ColumnMap("c", "c", "INTEGER")])
        )
    with pytest.raises(FileError, match="63 bytes"):
        export_sql(
            frame(c=["007"]), script, ScriptOptions("postgresql", "t" * 64, [ColumnMap("c", "c")])
        )
    assert not script.exists()


# --- PostgreSQL ---


def test_postgres_password_is_never_shown():
    settings = PostgresSettings(
        host="127.0.0.1", port=1, database="d", user="u", password="segredo-123"
    )
    assert "segredo" not in repr(settings)
    with pytest.raises(DatabaseError) as caught:
        PostgresDatabase(settings)
    assert "segredo" not in str(caught.value)
    assert "127.0.0.1:1: o servidor recusou a conexão" in str(caught.value)


@pytest.fixture
def postgres():
    """Requer banco descartável: DATAFLOW_TEST_POSTGRES=host:porta:banco:usuario:senha."""
    address = os.environ.get("DATAFLOW_TEST_POSTGRES")
    if not address:
        pytest.skip("DATAFLOW_TEST_POSTGRES não definido")
    host, port, database, user, password = address.split(":", 4)
    settings = PostgresSettings(host, int(port), database, user, password)
    schema = "dataflow_teste"
    db = PostgresDatabase(settings, read_only=False)
    db.execute(f"CREATE SCHEMA {schema}")
    db.execute(f"""CREATE TABLE {schema}.clientes (codigo text PRIMARY KEY, nome varchar(20) NOT
        NULL, saldo numeric(10,2) CHECK (saldo > -100), cadastro date, visto timestamptz)""")
    db.commit()
    yield settings, schema, db
    db.rollback()
    db.execute(f"DROP SCHEMA {schema} CASCADE")
    db.commit()
    db.close()


@pytest.mark.postgres
def test_postgres_migration(postgres):
    settings, schema, _ = postgres

    def connect(read_only):
        return PostgresDatabase(settings, read_only)

    df = frame(
        codigo=["001", "2"],
        nome=["Ana", "D'Ávila %s"],
        saldo=[Decimal("1250.90"), Decimal("-500")],
        cadastro=[dt.date(2025, 12, 31), None],
        visto=[dt.datetime(2025, 1, 1, 8), None],
    )
    columns = [ColumnMap(c, c, rule="local_zone" if c == "visto" else "direct") for c in df]
    chosen = MigrationPlan(schema, "clientes", "insert", columns)
    failed = execute(connect, df, chosen)
    assert failed.state == migration.ROLLED_BACK
    assert failed.destination_count is None
    good = df.iloc[:1]
    assert execute(connect, good, chosen).destination_count == 1
    assert execute(connect, good, chosen).rejected == 1
    chosen.mode, chosen.key = "upsert", ["codigo"]
    df["saldo"] = [Decimal("1.10"), Decimal("2.20")]
    result = execute(connect, df, chosen)
    assert (result.updated, result.inserted, result.destination_count) == (1, 1, 2)
    created = MigrationPlan(
        schema,
        'nova "100%"',
        "create",
        [ColumnMap("codigo", "código %", "TEXT"), ColumnMap("saldo", "saldo", "NUMERIC(10,2)")],
    )
    assert execute(connect, df, created).destination_count == 2


@pytest.mark.postgres
def test_postgres_script_executes(postgres, tmp_path):
    _, schema, db = postgres
    script = tmp_path / "carga.sql"
    export_sql(
        frame(**SCRIPT_DATA),
        script,
        ScriptOptions("postgresql", "script", SCRIPT_COLUMNS, schema=schema),
    )
    db._connection.rollback()
    db._connection.autocommit = True
    db._connection.execute(script.read_text(encoding="utf-8"))
    db._connection.autocommit = False
    data = db.read_table(schema, "script").df
    assert data["nome"].tolist() == SCRIPT_DATA["nome"]
    assert data["valor"].tolist() == SCRIPT_DATA["valor"]
    assert data["ok"].tolist() == [True, False]


@pytest.mark.postgres
def test_postgres_import_keeps_values_python_cannot_represent(postgres):
    _, schema, db = postgres
    db.execute(f"CREATE TABLE {schema}.tipos (d date, t timestamptz, i interval, h time, j json)")
    db.execute(
        f"INSERT INTO {schema}.tipos VALUES ('2025-12-31', NULL, '1 mon', '24:00', "
        """'{"n": 1.10, "g": 12345678901234567890.123}'), """
        "('infinity', '-infinity', NULL, NULL, NULL), ('0044-03-15 BC', NULL, NULL, NULL, NULL)"
    )
    data = db.read_table(schema, "tipos").df
    assert data["d"].tolist() == [dt.date(2025, 12, 31), "infinity", "0044-03-15 BC"]
    assert data["t"].tolist() == [None, "-infinity", None]
    assert data.iloc[0, 2:].tolist() == [
        "1 mon",
        "24:00:00",
        '{"n": 1.10, "g": 12345678901234567890.123}',
    ]


@pytest.mark.postgres
def test_postgres_structure_is_respected(postgres):
    settings, schema, db = postgres
    db.execute(f"CREATE TABLE {schema}.uf (sigla char(2) PRIMARY KEY)")
    db.execute(f"INSERT INTO {schema}.uf VALUES ('SP')")
    db.execute(f"""CREATE TABLE {schema}.lojas (id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        cod text UNIQUE NOT NULL, uf char(2) REFERENCES {schema}.uf, v numeric(8,2)
        CHECK (v < 100), dobro numeric GENERATED ALWAYS AS (v * 2) STORED)""")
    db.commit()

    def connect(read_only):
        return PostgresDatabase(settings, read_only)

    def chosen(*names, **options):
        return MigrationPlan(schema, "lojas", "insert", [ColumnMap(n, n) for n in names], **options)

    df = frame(cod=["A", "B", "C"], uf=["SP", "XX", None])
    consult = connect(True)
    simulation = simulate(consult, df, chosen("cod", "uf"))
    assert (simulation.valid, simulation.rejected) == (2, [1])
    assert simulation.issues["category"].tolist() == ["Referência inexistente"]
    with pytest.raises(DatabaseError, match="read-only"):
        consult.execute(f"INSERT INTO {schema}.uf VALUES ('MG')")
    consult.close()
    assert db.count(schema, "lojas") == 0
    db.commit()

    computed = execute(connect, frame(cod=["Z"], dobro=["1"]), chosen("cod", "dobro"))
    assert computed.error.endswith("é calculada pelo banco e não recebe valores.")
    batches = frame(cod=list("ABCDEF"), v=["1", "2", "3", "4", "500", "6"])
    partial = execute(connect, batches, chosen("cod", "v", atomic=False, batch_size=2))
    assert (partial.state, partial.confirmed) == (migration.PARTIAL, 4)
    assert db.count(schema, "lojas") == 4


@pytest.mark.postgres
def test_postgres_connection_failures_are_explained(postgres):
    settings, *_ = postgres
    for change, message in (
        ({"password": "errada-123"}, "usuário ou senha recusados"),
        ({"database": "nao_existe_dataflow"}, "o banco não existe"),
    ):
        with pytest.raises(DatabaseError, match=message) as caught:
            PostgresDatabase(replace(settings, **change))
        assert "errada-123" not in str(caught.value)
