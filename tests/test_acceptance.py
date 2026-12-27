"""Fluxo de aceitação de ponta a ponta com as duas bases sintéticas de ``examples``."""

import datetime as dt
import hashlib
import sqlite3
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from dataflow.core import compare as cmp
from dataflow.core.compare import CompareOptions, compare, suggest_mapping
from dataflow.core.duplicates import find_duplicates
from dataflow.core.pipeline import build_preview, make_step
from dataflow.core.project import Dataset
from dataflow.core.quality import analyze
from dataflow.database import migration
from dataflow.database.migration import ColumnMap, MigrationPlan, execute, simulate
from dataflow.database.schema import suggest_type
from dataflow.database.sql_script import ScriptOptions, export_sql
from dataflow.database.sqlite import SqliteDatabase
from dataflow.io.files import initial_source, read_file
from dataflow.io.report import build_report, export_report
from dataflow.io.writers import ExportOptions, export_table

EXAMPLES = Path(__file__).parent.parent / "examples"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_full_flow(tmp_path):
    source_a, source_b = EXAMPLES / "clientes_a.csv", EXAMPLES / "clientes_b.csv"
    originals = digest(source_a), digest(source_b)

    # 1 e 2. Importar e visualizar
    dataset = Dataset(read_file(initial_source(source_a)))
    pipeline = dataset.pipeline
    snapshot = pipeline.original.copy(deep=True)
    assert pipeline.original.shape == (43, 10)
    assert not dataset.rejected
    assert pipeline.original.loc[2, "codigo"] == "000001"

    # 3. Detectar problemas
    quality = analyze(pipeline.original)
    columns = {c.name: c for c in quality.columns}
    assert {
        n: columns[n].recommended
        for n in ("codigo", "cpf", "telefone", "email", "cadastro", "valor", "uf")
    } == {
        "codigo": "identifier",
        "cpf": "cpf",
        "telefone": "phone",
        "email": "email",
        "cadastro": "date",
        "valor": "number",
        "uf": "state",
    }
    assert columns["cpf"].invalid == 1
    assert (columns["cadastro"].invalid, columns["cadastro"].warnings) == (2, 1)
    assert columns["email"].invalid == 1
    assert quality.duplicates.surplus_count == 2

    # 4 a 9. Tratar com prévia; o resultado aplicado é o mesmo da prévia
    def apply(operation, **params):
        step = make_step(operation, **params)
        preview = build_preview(pipeline, pipeline.with_step(step), step.uid)
        pipeline.commit(preview.steps)
        assert pipeline.run().df is preview.result.df
        return preview

    assert apply("trim", columns=["nome"]).changed_rows == 1
    assert apply("collapse_spaces", columns=["nome"]).changed_rows == 2
    apply("change_case", columns=["nome"])
    assert pipeline.run().df.loc[2, "nome"] == "Maria da Silva"
    assert pipeline.run().df.loc[3, "nome"] == "João dos Santos"

    phones = apply("normalize_phone", columns=["telefone"], output="international")
    assert set(phones.issues["reason"]) == {
        "Telefone sem DDD",
        "DDD 20 não existe",
        "Telefone internacional mantido como está",
    }

    dates = apply("convert_dates", columns=["cadastro"], order="auto")
    assert dates.issues[["row", "category"]].values.tolist() == [
        [7, "Data inválida"],
        [8, "Data inválida"],
        [9, "Data ambígua"],
    ]
    current = pipeline.run().df
    assert current.loc[7, "cadastro"] == "31/02/2025"
    assert isinstance(current.loc[2, "cadastro"], dt.date)

    apply("convert_numbers", columns=["valor"], style="br", places=2)
    assert pipeline.run().df.loc[15, "valor"] == Decimal("1250.90")
    apply("normalize_email", columns=["email"])

    assert find_duplicates(pipeline.run().df, ["cpf"]).blank_key_count == 2
    removed = apply("remove_duplicates", columns=["codigo"], keep="complete")
    assert removed.removed.tolist() == [42, 43, 44]
    treated = pipeline.run().df
    assert len(treated) == 40

    # 10 e 11. Desfazer e refazer
    pipeline.undo()
    assert len(pipeline.run().df) == 43
    pipeline.redo()
    assert pipeline.run().df.equals(treated)

    # 12. Comparar com a segunda base
    base_b = read_file(initial_source(source_b)).df
    pairs = {m.source: m for m in suggest_mapping(list(treated.columns), list(base_b.columns))}
    assert (pairs["nome"].target, pairs["nome"].exact) == ("nome_completo", False)
    comparison = compare(
        treated,
        base_b,
        [("codigo", "codigo")],
        [
            ("cidade", "cidade"),
            ("uf", "uf"),
            ("status", "status"),
            ("valor", "valor"),
            ("nome", "nome_completo"),
        ],
        CompareOptions(ignore_case=True, ignore_spaces=True, tolerance=Decimal("0.001")),
    )
    assert comparison.counts == {
        cmp.EQUAL: 35,
        cmp.CHANGED: 3,
        cmp.NEW: 3,
        cmp.MISSING: 2,
        cmp.DUPLICATED: 0,
        cmp.INVALID_KEY: 0,
        cmp.UNRELIABLE: 0,
    }
    changed = set(
        zip(comparison.differences["key"], comparison.differences["column_a"], strict=True)
    )
    assert {("000025", "cidade"), ("000026", "status"), ("000027", "valor")} <= changed

    # 13. Exportar para Excel
    workbook = tmp_path / "clientes.xlsx"
    export_table(treated, workbook, ExportOptions(), protected=[source_a, source_b])
    sheet = load_workbook(workbook).active
    assert sheet.max_row == 41
    assert sheet["A2"].value == "000001"

    # 14. Gerar script SQL e executá-lo num banco descartável
    maps = [ColumnMap(c, c, suggest_type(treated[c])) for c in treated.columns]
    types = {m.source: m.type for m in maps}
    assert types["codigo"] == "TEXT"
    assert types["valor"].startswith("NUMERIC")
    assert types["cadastro"] == "TEXT"  # há datas inválidas: a coluna não é toda de datas
    script = tmp_path / "clientes.sql"
    export_sql(treated, script, ScriptOptions("sqlite", "clientes", maps, primary_key=["codigo"]))
    connection = sqlite3.connect(":memory:")
    connection.executescript(script.read_text(encoding="utf-8"))
    assert connection.execute("SELECT count(*) FROM clientes").fetchone() == (40,)
    connection.close()

    # 15. Simular e migrar para um SQLite temporário
    target = tmp_path / "destino.db"
    plan = MigrationPlan("", "clientes", "create", maps, key=["codigo"])
    dry = SqliteDatabase(target)
    simulation = simulate(dry, treated, plan)
    dry.close()
    assert (simulation.valid, len(simulation.rejected)) == (40, 0)
    assert not target.exists()
    outcome = execute(lambda read_only: SqliteDatabase(target, read_only), treated, plan)
    assert outcome.state == migration.COMMITTED

    # 16 e 17. Reler, conferir valores e contagens
    database = SqliteDatabase(target)
    stored = database.read_table("", "clientes").df
    assert outcome.destination_count == len(stored) == len(treated)
    for name in treated.columns:
        assert [database.canonical(v) for v in stored[name]] == [
            database.canonical(v) for v in treated[name]
        ]
    database.close()

    # 18. Relatório final
    report = tmp_path / "relatorio.xlsx"
    result = pipeline.run()
    sheets = build_report(dataset, result, analyze(result.df), migration=(plan, outcome))
    export_report(sheets, report, "Inconsistências")
    assert load_workbook(report).sheetnames == [
        "Resumo",
        "Colunas",
        "Inconsistências",
        "Transformações",
        "Linhas rejeitadas",
        "Migração",
    ]

    assert (digest(source_a), digest(source_b)) == originals
    assert pipeline.original.equals(snapshot)
