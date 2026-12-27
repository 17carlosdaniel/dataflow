import csv
import datetime as dt
import json
import tempfile
from decimal import Decimal

import pandas as pd
import pytest
from openpyxl import Workbook, load_workbook

from dataflow.core.tasks import CancelledError, TaskContext
from dataflow.core.values import frame_from_columns
from dataflow.io.common import FileError
from dataflow.io.files import initial_source, read_file
from dataflow.io.writers import ExportOptions, export_csv, export_table, export_xlsx


def load(path, limit=None, **options):
    return read_file(initial_source(path) | options, limit)


def write(path, text, encoding="utf-8"):
    path.write_bytes(text.encode(encoding))
    return path


# --- CSV ---


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
def test_delimiter_is_detected(tmp_path, delimiter):
    path = write(
        tmp_path / "a.csv", f"id{delimiter}nome\r\n1{delimiter}Ana\r\n2{delimiter}Beto\r\n"
    )
    data = load(path)
    assert data.source["delimiter"] == delimiter
    assert data.df["nome"].tolist() == ["Ana", "Beto"]
    assert data.df.index.tolist() == [2, 3]


@pytest.mark.parametrize(
    "encoding,detected",
    [("utf-8", "utf-8"), ("utf-8-sig", "utf-8-sig"), ("cp1252", "cp1252"), ("utf-16", "utf-16")],
)
def test_encodings(tmp_path, encoding, detected):
    data = load(write(tmp_path / "a.csv", "nome;cidade\nJoão;São Paulo\n", encoding))
    assert data.source["encoding"] == detected
    assert data.df.loc[2].tolist() == ["João", "São Paulo"]


def test_wrong_encoding_reports_line(tmp_path):
    path = write(tmp_path / "a.csv", "nome\nAna\nJoão\n", "cp1252")
    with pytest.raises(FileError, match="linha 3"):
        load(path, encoding="utf-8")


def test_identifiers_and_literals_stay_as_text(tmp_path):
    path = write(tmp_path / "a.csv", "codigo,x\n000123,NA\n01234567890,NULL\n00123-456,N/A\n1e5,\n")
    df = load(path).df
    assert df["codigo"].tolist() == ["000123", "01234567890", "00123-456", "1e5"]
    assert df["x"].tolist() == ["NA", "NULL", "N/A", None]
    assert load(path, empty_as_null=False).df["x"].tolist()[-1] == ""
    assert load(path, null_markers=["NA"]).df["x"].tolist() == [None, "NULL", "N/A", None]


def test_duplicate_and_blank_headers(tmp_path):
    data = load(write(tmp_path / "a.csv", "nome,nome,,nome_2\n1,2,3,4\n"))
    assert data.df.columns.tolist() == ["nome", "nome_3", "coluna_3", "nome_2"]
    assert len(data.notes) == 2


def test_bad_rows_are_reported_with_content(tmp_path):
    path = write(tmp_path / "a.csv", 'a,b\n1,2\n1,2,3\n"x"y,2\n5\n\n"multi\nlinha",8\n')
    data = load(path)
    assert data.df["a"].tolist() == ["1", "multi\nlinha"]
    assert data.df.index.tolist() == [2, 7]
    assert [(line, content) for line, _, content in data.rejected] == [
        (3, "1,2,3"),
        (4, '"x"y,2'),
        (5, "5"),
    ]
    assert "linhas 6" in data.notes[0]
    kept = load(path, bad_rows="keep")
    assert kept.df.loc[3].tolist() == ["1", "2", "3"]
    assert kept.df.loc[5].tolist() == ["5", None, None]


def test_unclosed_quote_is_not_silent(tmp_path):
    data = load(write(tmp_path / "a.csv", 'a,b\n1,2\n"3,4\n5,6\n'))
    assert len(data.df) == 1
    line, reason, content = data.rejected[0]
    assert line == 3
    assert "até a 4" in reason
    assert "5,6" in content


def test_header_position_and_skipped_rows(tmp_path):
    path = write(tmp_path / "a.csv", "Relatório\n\nid,nome\n(unid),(texto)\n1,Ana\n")
    data = load(path, delimiter=",", header_row=3, skip_rows=1)
    assert data.df.to_dict("list") == {"id": ["1"], "nome": ["Ana"]}
    no_header = load(path, delimiter=",", header_row=0, skip_rows=4)
    assert no_header.df.columns.tolist() == ["coluna_1", "coluna_2"]


def test_empty_and_invalid_files(tmp_path):
    with pytest.raises(FileError, match="vazio"):
        load(write(tmp_path / "a.csv", ""))
    with pytest.raises(FileError, match="não é um XLSX"):
        load(write(tmp_path / "a.xlsx", "isto não é um zip"))
    with pytest.raises(FileError, match="JSON inválido"):
        read_file({"kind": "json", "path": str(write(tmp_path / "a.json", "{x"))})
    with pytest.raises(FileError, match="não encontrado"):
        load(tmp_path / "nada.csv")
    with pytest.raises(FileError, match="não suportado"):
        load(write(tmp_path / "a.pdf", "x"))


def test_preview_limit_is_flagged(tmp_path):
    path = write(tmp_path / "a.csv", "a\n" + "\n".join(map(str, range(50))))
    assert load(path, limit=10).truncated
    assert len(load(path, limit=10).df) == 10
    assert not load(path).truncated


def test_cancelled_import_raises(tmp_path):
    path = write(tmp_path / "a.csv", "a\n1\n")
    context = TaskContext()
    context.cancel()
    with pytest.raises(CancelledError):
        read_file(initial_source(path), None, context)


# --- Excel ---


@pytest.fixture
def workbook(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Clientes"
    sheet.append(["codigo", "nome", "nome", "cadastro", "valor", "total"])
    sheet.append([7, "Ana", "x", dt.datetime(2025, 12, 31), 1250.9, "=E2*2"])
    sheet["A2"].number_format = "00000"
    sheet["D2"].number_format = "dd/mm/yyyy"
    sheet.append(["00123", "Beto", None, dt.datetime(2025, 1, 2, 8, 30), 10, None])
    sheet.append([None] * 6)
    sheet.append(["9", "Oculto", None, None, None, None])
    sheet.row_dimensions[5].hidden = True
    sheet.append(["grupo", "Caio", None, None, None, None])
    sheet.append([None, "Davi", None, None, None, None])
    sheet.merge_cells("A6:A7")
    other = book.create_sheet("Produtos")
    other.append(["sku"])
    other.append(["0001"])
    path = tmp_path / "base.xlsx"
    book.save(path)
    return path


def test_excel_values_and_observations(workbook):
    data = load(workbook)
    df = data.df
    assert df.columns.tolist() == ["codigo", "nome", "nome_2", "cadastro", "valor", "total"]
    assert df.loc[2, "codigo"] == "00007"
    assert df.loc[2, "cadastro"] == dt.date(2025, 12, 31)
    assert df.loc[3, "cadastro"] == dt.datetime(2025, 1, 2, 8, 30)
    assert df.loc[2, "valor"] == Decimal("1250.9")
    assert df.loc[3, "codigo"] == "00123"
    assert df.index.tolist() == [2, 3, 5, 6, 7]
    categories = set(data.issues["category"])
    assert categories == {"Formatação do Excel", "Fórmula sem resultado"}
    text = " ".join(data.notes)
    for expected in ("fórmula", "mescladas", "ocultas", "vazias", "duplicado"):
        assert expected in text


def test_excel_options(workbook):
    assert load(workbook, sheet="Produtos").df["sku"].tolist() == ["0001"]
    assert load(workbook, formulas="text").df.loc[2, "total"] == "=E2*2"
    assert 5 not in load(workbook, skip_hidden=True).df.index
    assert load(workbook, fill_merged=True).df.loc[7, "codigo"] == "grupo"
    assert load(workbook, columns=["nome"]).df.columns.tolist() == ["nome"]
    with pytest.raises(FileError, match="não existe"):
        load(workbook, sheet="Nada")


# --- JSON ---


def test_nested_json(tmp_path):
    content = {
        "gerado": "2025",
        "dados": {
            "clientes": [
                {"id": 1, "endereco": {"cidade": "Campinas"}, "tags": ["a", "b"], "valor": 10.10},
                {"id": 2, "endereco": {"cidade": "Natal"}, "tags": []},
            ]
        },
    }
    path = write(tmp_path / "a.json", json.dumps(content))
    data = load(path)
    assert data.source["path_to_records"] == "dados/clientes"
    assert data.df["endereco.cidade"].tolist() == ["Campinas", "Natal"]
    assert data.df["tags"].tolist() == ['["a", "b"]', "[]"]
    assert data.df["valor"].tolist() == [Decimal("10.1"), None]
    text = " ".join(data.notes)
    assert "gerado" in text
    assert "“valor” não existe em 1" in text
    exploded = load(path, explode="tags")
    assert len(exploded.df) == 3
    assert "2 registros viraram 3 linhas" in " ".join(exploded.notes)
    assert load(path, flatten=False).df["endereco"].tolist()[0] == '{"cidade": "Campinas"}'


def test_json_lines_and_repeated_keys(tmp_path):
    path = write(tmp_path / "a.jsonl", '{"a": 1}\n{quebrado\n{"a": 0, "b": false}\n[1]\n')
    data = load(path)
    assert data.df["a"].tolist() == [1, 0]
    assert data.df["b"].tolist() == [None, False]
    assert [line for line, *_ in data.rejected] == [2, 4]
    with pytest.raises(FileError, match="mais de uma vez"):
        read_file({"kind": "json", "path": str(write(tmp_path / "b.json", '[{"a":1,"a":2}]'))})


# --- exportação ---


@pytest.fixture
def table():
    return frame_from_columns(
        {
            "codigo": ["000123", "=1+1", "+5511999999999"],
            "valor": [Decimal("1250.90"), None, Decimal("12345678901234567.89")],
            "data": [dt.date(2025, 12, 31), dt.datetime(2025, 1, 2, 8, 30), None],
            "ok": [True, False, None],
        },
        pd.Index([2, 3, 4]),
    )


def test_csv_round_trip_and_formula_protection(tmp_path, table):
    path = tmp_path / "saida.csv"
    result = export_table(table, path, ExportOptions(date_format="br", null_text="NULO"))
    assert "1 células" in result.notes[0]
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream, delimiter=";"))
    assert rows[1] == ["000123", "1250,90", "31/12/2025", "verdadeiro"]
    assert rows[2] == ["'=1+1", "NULO", "02/01/2025 08:30:00", "falso"]
    assert rows[3][:2] == ["+5511999999999", "12345678901234567,89"]
    export_csv(table, path, ExportOptions(protect_formulas=False))
    assert "'=1+1" not in path.read_text(encoding="utf-8-sig")


def test_xlsx_never_writes_formula(tmp_path, table):
    path = tmp_path / "saida.xlsx"
    result = export_table(table, path)
    assert "15 dígitos" in result.notes[0]
    sheet = load_workbook(path).active
    assert (sheet["A3"].value, sheet["A3"].data_type) == ("=1+1", "s")
    assert sheet["A2"].value == "000123"
    assert sheet["B2"].value == 1250.9
    assert sheet["B4"].value == "12345678901234567.89"
    assert sheet["C2"].value == dt.datetime(2025, 12, 31)


def test_json_keeps_exact_decimals(tmp_path, table):
    path = tmp_path / "saida.json"
    export_table(table, path)
    rows = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    assert rows[2]["valor"] == Decimal("12345678901234567.89")
    assert rows[0]["ok"] is True
    export_table(table, tmp_path / "saida.jsonl")
    assert len((tmp_path / "saida.jsonl").read_text(encoding="utf-8").splitlines()) == 3


def test_export_never_replaces_source_or_leaves_partial_file(tmp_path, table):
    path = write(tmp_path / "origem.csv", "conteúdo original")
    with pytest.raises(FileError, match="originais"):
        export_csv(table, path, ExportOptions(), protected=[path])
    with pytest.raises(FileError, match="codificação"):
        export_csv(
            frame_from_columns({"a": ["漢"]}, pd.Index([1])), path, ExportOptions(encoding="cp1252")
        )
    context = TaskContext()
    context.cancel()
    with pytest.raises(CancelledError):
        export_csv(table, path, ExportOptions(), context=context)
    assert path.read_text(encoding="utf-8") == "conteúdo original"
    assert [p.name for p in tmp_path.iterdir()] == ["origem.csv"]


def test_export_errors_are_explained(tmp_path, monkeypatch, table):
    with pytest.raises(FileError, match="não encontrado"):
        export_csv(table, tmp_path / "nao" / "existe.csv", ExportOptions())
    long_text = frame_from_columns({"a": ["x" * 40_000]}, pd.Index([9]))
    temporary = tmp_path / "temporarios"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    with pytest.raises(FileError, match="Registro 9.*Nada foi truncado"):
        export_xlsx({"x": long_text}, tmp_path / "a.xlsx", ExportOptions())
    assert list(temporary.iterdir()) == []
    with pytest.raises(FileError, match="ao menos uma coluna"):
        export_csv(table, tmp_path / "a.csv", ExportOptions(columns=[]))


def test_excel_row_limit(tmp_path, monkeypatch, table):
    monkeypatch.setattr("dataflow.io.writers.EXCEL_MAX_ROWS", 3)
    with pytest.raises(FileError, match="o Excel aceita"):
        export_table(table, tmp_path / "a.xlsx")


def test_file_open_elsewhere_is_reported(tmp_path, monkeypatch, table):
    def locked(*_):
        raise PermissionError(13, "negado")

    monkeypatch.setattr("dataflow.core.project.os.replace", locked)
    with pytest.raises(FileError, match="aberto em outro programa"):
        export_table(table, tmp_path / "a.csv")
    assert list(tmp_path.iterdir()) == []
