import json
from decimal import Decimal

import pandas as pd
import pytest

from dataflow.core import compare as cmp
from dataflow.core.compare import CompareError, CompareOptions, compare, suggest_mapping
from dataflow.core.pipeline import make_step
from dataflow.core.project import Dataset, ImportedData, ProjectError, load_project, save_project
from dataflow.core.quality import analyze
from dataflow.core.values import frame_from_columns
from dataflow.io.report import build_report, comparison_tables, export_report


def frame(start=2, **columns):
    size = len(next(iter(columns.values())))
    return frame_from_columns(columns, pd.RangeIndex(start, size + start))


def statuses(result):
    return {
        (key, status)
        for key, status in zip(result.records["key"], result.records["status"], strict=True)
    }


def test_classification_covers_every_record():
    a = frame(id=["1", "2", "3", "5", "5", None, "007"], nome=list("abcdefg"))
    b = frame(id=["1", "2", "4", "5", "", "7"], nome=["a", "X", "n", "z", "y", "g"])
    result = compare(a, b, [("id", "id")], [("nome", "nome")])
    assert statuses(result) == {
        ("1", cmp.EQUAL),
        ("2", cmp.CHANGED),
        ("3", cmp.MISSING),
        ("4", cmp.NEW),
        ("5", cmp.DUPLICATED),
        ("5", cmp.UNRELIABLE),
        ("", cmp.INVALID_KEY),
        ("007", cmp.UNRELIABLE),
        ("7", cmp.UNRELIABLE),
    }
    records = result.records
    assert sorted(records["row_a"].dropna()) == a.index.tolist()
    assert sorted(records["row_b"].dropna()) == b.index.tolist()
    assert sum(result.counts.values()) == len(records)


def test_many_to_many_does_not_multiply():
    a = frame(id=["1"] * 100, v=["x"] * 100)
    b = frame(id=["1"] * 100, v=["y"] * 100)
    result = compare(a, b, [("id", "id")], [("v", "v")])
    assert len(result.records) == 200
    assert result.differences.empty


def test_different_column_names_and_side_by_side_values():
    a = frame(codigo=["1025"], cidade=["Campinas"], situacao=["Inativo"])
    b = frame(cod=["1025"], municipio=["São Paulo"], status=["Ativo"])
    result = compare(a, b, [("codigo", "cod")], [("cidade", "municipio"), ("situacao", "status")])
    assert result.differences[["column_a", "column_b", "before", "after"]].values.tolist() == [
        ["cidade", "municipio", "Campinas", "São Paulo"],
        ["situacao", "status", "Inativo", "Ativo"],
    ]


def test_options_reduce_irrelevant_differences():
    a = frame(id=["1"], nome=["ANA  LIMA"], data=["31/12/2025"], valor=["10,00"])
    b = frame(id=["1"], nome=["Ana Lima"], data=["2025-12-31"], valor=[Decimal("10.01")])
    columns = [(c, c) for c in ("nome", "data", "valor")]
    assert len(compare(a, b, [("id", "id")], columns).differences) == 3
    options = CompareOptions(True, True, True, "dmy", Decimal("0.01"), "br")
    assert compare(a, b, [("id", "id")], columns, options).counts[cmp.EQUAL] == 1


def test_composite_keys_do_not_collide():
    a = frame(x=["a | b"], y=["c"], v=["1"])
    b = frame(x=["a"], y=["b | c"], v=["1"])
    result = compare(a, b, [("x", "x"), ("y", "y")], [("v", "v")])
    assert result.counts[cmp.EQUAL] == 0
    partial = compare(frame(x=["a"], y=[None]), b, [("x", "x"), ("y", "y")], [])
    assert partial.counts[cmp.INVALID_KEY] == 1


def test_invalid_configuration():
    df = frame(id=["1"])
    with pytest.raises(CompareError):
        compare(df, df, [], [])
    with pytest.raises(CompareError, match="base B"):
        compare(df, df, [("id", "nada")], [])


def test_mapping_suggestions_mark_uncertain_pairs():
    found = {
        m.source: (m.target, m.exact)
        for m in suggest_mapping(
            ["Código", "nome_cliente", "xyz"], ["codigo", "nome_completo", "saldo"]
        )
    }
    assert found["Código"] == ("codigo", True)
    assert found["nome_cliente"] == ("nome_completo", False)
    assert found["xyz"] == (None, False)


def make_dataset():
    df = frame(nome=[" Ana ", "Beto"], cpf=["529.982.247-25", "111.111.111-11"])
    dataset = Dataset(
        ImportedData(
            "clientes",
            df,
            {"kind": "csv", "path": "clientes.csv"},
            rejected=[(9, "campos", "Fulano;1")],
        )
    )
    dataset.pipeline.commit([make_step("trim", columns=["nome"])])
    return dataset


def test_project_round_trip_has_no_client_data(tmp_path):
    dataset = make_dataset()
    path = tmp_path / "p.dataflow"
    save_project(path, [dataset])
    text = path.read_text(encoding="utf-8")
    assert "Beto" not in text
    assert "529" not in text
    entry = load_project(path)[0]
    assert entry["name"] == "clientes"
    assert entry["steps"][0].operation == "trim"
    for bad in (
        "x",
        "{}",
        '{"application":"DataFlow","version":9}',
        '{"application":"DataFlow","version":1,"datasets":[{"source":{},'
        '"steps":[{"operation":"eval"}]}]}',
    ):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ProjectError):
            load_project(path)


def test_report_masks_values_by_default(tmp_path):
    dataset = make_dataset()
    result = dataset.pipeline.run()
    sheets = build_report(dataset, result, analyze(result.df))
    path = tmp_path / "r.json"
    export_report(sheets, path, "Inconsistências")
    text = path.read_text(encoding="utf-8")
    assert "111.111" not in text
    assert "Fulano" not in text
    content = json.loads(text)
    assert content["Inconsistências"][0]["Valor"] == "1**.***.***-*1"
    assert content["Transformações"][0]["Operação"] == "Remover espaços nas pontas: nome"
    full = build_report(dataset, result, analyze(result.df), policy="full")
    assert "111.111.111-11" in full["Inconsistências"]["Valor"].tolist()
    export_report(sheets, tmp_path / "r.xlsx", "Inconsistências")
    assert "só a tabela" in export_report(sheets, tmp_path / "r.csv", "Inconsistências").notes[0]


def test_comparison_report(tmp_path):
    a, b = frame(id=["1"], v=["x"]), frame(id=["1"], v=["y"])
    tables = comparison_tables(compare(a, b, [("id", "id")], [("v", "v")]))
    assert tables["Diferenças"]["Atual"].tolist() == ["y"]
    export_report(tables, tmp_path / "c.xlsx", "Diferenças")
