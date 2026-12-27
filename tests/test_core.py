import datetime as dt
from decimal import Decimal

import pandas as pd
import pytest

from dataflow.core import brazil, dates, numbers
from dataflow.core.duplicates import find_duplicates, surplus_rows
from dataflow.core.operations import OPERATIONS, OperationError
from dataflow.core.pipeline import (
    Pipeline,
    RecipeError,
    build_preview,
    check_steps,
    make_step,
    recipe_from_json,
    recipe_to_json,
)
from dataflow.core.quality import analyze, recommend_type
from dataflow.core.tasks import CancelledError, TaskContext
from dataflow.core.values import blank_kind, frame_from_columns, is_blank, mask_value


def frame(**columns):
    size = len(next(iter(columns.values())))
    return frame_from_columns(columns, pd.RangeIndex(2, size + 2))


def apply(df, operation, **params):
    return OPERATIONS[operation].run(df, make_step(operation, **params).params)


def values(result, column):
    return result.df[column].tolist()


# --- vazios ---


@pytest.mark.parametrize("value", [0, False, Decimal(0), "0", "NA", "NULL", "N/A"])
def test_zero_false_and_literal_markers_are_not_blank(value):
    assert not is_blank(value)


def test_blank_kinds_are_distinguished():
    assert [blank_kind(v) for v in (None, float("nan"), "", "  ", "x")] == [
        "nulo",
        "NaN",
        "texto vazio",
        "apenas espaços",
        None,
    ]
    assert blank_kind("N/A", {"N/A"}) == "marcador"


def test_markers_become_null_only_when_configured():
    df = frame(a=["NA", "", "x", " "])
    assert values(apply(df, "blanks_to_null", columns=["a"]), "a") == ["NA", None, "x", None]
    result = apply(df, "blanks_to_null", columns=["a"], markers="NA", empty=False)
    assert values(result, "a") == [None, "", "x", " "]


def test_fill_methods():
    df = frame(a=[None, "x", "", "y"], n=[Decimal("1.50"), None, Decimal("2.50"), 0])
    previous = apply(df, "fill_blanks", columns=["a"], method="previous")
    assert values(previous, "a") == [None, "x", "x", "y"]
    assert previous.issues["row"].tolist() == [2]
    assert values(apply(df, "fill_blanks", columns=["a"], method="next"), "a") == [
        "x",
        "x",
        "y",
        "y",
    ]
    assert values(apply(df, "fill_blanks", columns=["a"], value="?"), "a") == ["?", "x", "?", "y"]
    assert values(apply(df, "fill_blanks", columns=["n"], method="mean"), "n")[1] == Decimal("1.33")
    with pytest.raises(OperationError, match="coluna numérica"):
        apply(df, "fill_blanks", columns=["a"], method="median")


# --- textos ---


def test_text_cleanup_keeps_accents():
    df = frame(nome=["   MARIA    DA SILVA  ", "JOSÉ D'ÁVILA-NETO ME", None])
    df = apply(df, "trim", columns=["nome"]).df
    df = apply(df, "collapse_spaces", columns=["nome"]).df
    assert values(apply(df, "change_case", columns=["nome"]), "nome") == [
        "Maria da Silva",
        "José D'Ávila-Neto ME",
        None,
    ]


def test_replace_is_literal_and_accent_removal_is_explicit():
    df = frame(a=["a.c", "abc", "São"])
    assert values(apply(df, "replace_value", columns=["a"], find=".", replacement="\\1"), "a") == [
        "a\\1c",
        "abc",
        "São",
    ]
    assert values(apply(df, "normalize_unicode", columns=["a"]), "a")[2] == "São"
    result = apply(df, "normalize_unicode", columns=["a"], remove_accents=True)
    assert values(result, "a")[2] == "Sao"


def test_split_keeps_remaining_text_and_concat_skips_blanks():
    df = frame(nome=["Ana Maria Souza", "Beto", None], uf=["SP", "", "RJ"])
    split = apply(df, "split_column", column="nome", new_columns="primeiro, resto")
    assert values(split, "resto") == ["Maria Souza", None, None]
    assert split.issues["row"].tolist() == [3]
    joined = apply(df, "concat_columns", columns=["nome", "uf"], separator="/", new_column="x")
    assert values(joined, "x") == ["Ana Maria Souza/SP", "Beto", "RJ"]


# --- datas ---


@pytest.mark.parametrize("text", ["31/02/2025", "29/02/2023", "31/12/25", "ontem"])
def test_invalid_dates_keep_original(text):
    outcome = dates.parse_date(text, "dmy")
    assert outcome.value == text
    assert outcome.category == dates.INVALID


def test_ambiguous_dates_are_not_guessed():
    outcome = dates.parse_date("03/04/2025")
    assert (outcome.value, outcome.category) == ("03/04/2025", dates.AMBIGUOUS)
    assert dates.parse_date("03/04/2025", "dmy").value == dt.date(2025, 4, 3)
    assert dates.parse_date("03/04/2025", "mdy").value == dt.date(2025, 3, 4)
    assert dates.parse_date("31/12/2025").value == dt.date(2025, 12, 31)
    assert dates.parse_date("2025-04-03").value == dt.date(2025, 4, 3)


def test_time_and_zone_are_preserved():
    moment = dates.parse_date("2025-12-31T10:20:30-03:00").value
    assert moment.isoformat() == "2025-12-31T10:20:30-03:00"
    kept = dates.convert_date("31/12/2025 08:00:00", "dmy", "date")
    assert kept.value == "31/12/2025 08:00:00"
    assert kept.problem
    assert dates.convert_date("31/12/2025 08:00", "dmy", "date", drop_time=True).value == dt.date(
        2025, 12, 31
    )


def test_excel_serial_needs_authorization():
    assert dates.parse_date("45000").problem
    assert dates.parse_date("45000", excel_serial=True).value == dt.date(2023, 3, 15)
    assert dates.parse_date("60", excel_serial=True).problem


# --- números ---


@pytest.mark.parametrize(
    "text,expected",
    [
        ("R$ 1.250,90", "1250.90"),
        ("1.250,90", "1250.90"),
        ("1250.90", "1250.90"),
        ("1,250.90", "1250.90"),
        ("(1.000,00)", "-1000.00"),
        ("-R$ 5,00", "-5.00"),
        ("10,00-", "-10.00"),
    ],
)
def test_money_is_exact(text, expected):
    value = numbers.parse_number(text).value
    assert isinstance(value, Decimal)
    assert str(value) == expected


@pytest.mark.parametrize(
    "text,category",
    [
        ("1.250", numbers.AMBIGUOUS),
        ("US$ 10,00", "Moeda divergente"),
        ("12,34,5", numbers.INVALID),
        ("1,5E+10", numbers.INVALID),
        ("-", numbers.INVALID),
    ],
)
def test_doubtful_numbers_are_flagged(text, category):
    outcome = numbers.parse_number(text)
    assert (outcome.value, outcome.category) == (text, category)


def test_rounding_requires_choice():
    kept = numbers.convert_number("10,005", "br", places=2)
    assert kept.value == "10,005"
    assert kept.problem
    assert numbers.convert_number("10,005", "br", places=2, rounding="half_up").value == Decimal(
        "10.01"
    )
    assert numbers.convert_number("10,005", "br", places=2, rounding="half_even").value == Decimal(
        "10.00"
    )


def test_integer_conversion_does_not_drop_leading_zeros():
    result = apply(frame(c=["000123", "7"]), "convert_numbers", columns=["c"], target="integer")
    assert values(result, "c") == ["000123", 7]
    assert len(result.issues) == 1


# --- dados brasileiros ---


def test_cnpj_official_alphanumeric_example():
    assert brazil.check_cnpj("12.ABC.345/01DE-35").value == "12ABC34501DE35"
    assert brazil.check_cnpj("12.ABC.345/01DE-36").problem
    assert brazil.check_cnpj("11.222.333/0001-81").value == "11222333000181"
    assert brazil.convert_document("12abc34501de35", "cnpj", "mask").value == "12.ABC.345/01DE-35"


def test_cpf():
    assert brazil.convert_document("52998224725", "cpf", "mask").value == "529.982.247-25"
    assert brazil.check_cpf("111.111.111-11").problem
    short = brazil.check_cpf("2998224725")
    assert short.value == "2998224725"
    assert "zeros" in short.suggestion


@pytest.mark.parametrize(
    "text,expected",
    [
        ("11999999999", "+5511999999999"),
        ("(11) 99999-9999", "+5511999999999"),
        ("+55 11 99999-9999", "+5511999999999"),
        ("011 3333-4444", "+551133334444"),
        ("(55) 99999-8888", "+5555999998888"),
        ("11 3333-4444 ramal 12", "+551133334444 ramal 12"),
    ],
)
def test_phone_formats(text, expected):
    assert brazil.convert_phone(text, "international").value == expected


@pytest.mark.parametrize(
    "text",
    [
        "99999-9999",
        "(20) 99999-9999",
        "11 8888-7777",
        "+1 212 555 0100",
        "11 99999-9999 / 11 98888-7777",
        "sem fone",
    ],
)
def test_doubtful_phones_stay_unchanged(text):
    outcome = brazil.convert_phone(text, "digits")
    assert outcome.value == text
    assert outcome.problem


def test_phone_extension_column():
    result = apply(
        frame(t=["11 3333-4444 ramal 12", None]),
        "normalize_phone",
        columns=["t"],
        extension="column",
    )
    assert values(result, "t") == ["(11) 3333-4444", None]
    assert values(result, "t_ramal") == ["12", None]


@pytest.mark.parametrize(
    "text,ok",
    [
        ("Ana@EXEMPLO.com", True),
        ("ana@exemplo", False),
        ("a na@exemplo.com", False),
        ("ana@@exemplo.com", False),
        ("ana@exemplo..com", False),
        ("ana.exemplo.com", False),
    ],
)
def test_email(text, ok):
    assert (brazil.convert_email(text).problem is None) is ok


def test_state_by_name():
    assert brazil.convert_state(" são paulo ").value == "SP"
    assert brazil.convert_state("XX").problem


# --- duplicados ---


def test_duplicates_ignore_blank_keys():
    df = frame(cpf=[None, "", "1", "1", "2"], nome=["a", "b", "c", "d", "e"])
    report = find_duplicates(df, ["cpf"])
    assert (report.group_count, report.record_count, report.surplus_count) == (1, 2, 1)
    assert report.blank_key_count == 2
    assert report.groups.index.tolist() == [4, 5]


def test_identical_rows_and_similar_names():
    df = frame(nome=["Ana Souza", "Ana Souza", "Ana Sousa", "ana  souza"], x=[None, None, "", ""])
    assert find_duplicates(df).groups.index.tolist() == [2, 3]
    assert find_duplicates(df, ["nome"], "loose").groups.index.tolist() == [2, 3, 5]


def test_duplicates_across_distant_blocks():
    keys = [str(i) for i in range(50_000)]
    keys[-1] = "0"
    assert find_duplicates(frame(k=keys), ["k"]).groups.index.tolist() == [2, 50_001]


def test_keep_strategies():
    df = frame(k=["1", "1", "1"], a=[None, "x", "x"], b=[None, "y", None])
    report = find_duplicates(df, ["k"])
    assert surplus_rows(df, report, "first").tolist() == [3, 4]
    assert surplus_rows(df, report, "last").tolist() == [2, 3]
    assert surplus_rows(df, report, "complete").tolist() == [2, 4]


# --- pipeline ---


def test_undo_redo_and_original_untouched():
    df = frame(nome=[" ana ", "beto"])
    snapshot = df.copy(deep=True)
    pipeline = Pipeline(df)
    pipeline.commit(pipeline.with_step(make_step("trim", columns=["nome"])))
    pipeline.commit(pipeline.with_step(make_step("change_case", columns=["nome"], mode="upper")))
    assert pipeline.run().df["nome"].tolist() == ["ANA", "BETO"]
    pipeline.undo()
    assert pipeline.run().df["nome"].tolist() == ["ana", "beto"]
    pipeline.redo()
    assert pipeline.run().df["nome"].tolist() == ["ANA", "BETO"]
    pd.testing.assert_frame_equal(pipeline.original, snapshot)


def test_preview_matches_applied_result():
    df = frame(nome=["  JOAO   SILVA ", "Ana"], tel=["11999999999", "123"])
    pipeline = Pipeline(df)
    step = make_step("normalize_phone", columns=["tel"])
    steps = pipeline.with_step(step)
    preview = build_preview(pipeline, steps, step.uid)
    assert preview.changes[["row", "column", "after"]].values.tolist() == [
        [2, "tel", "(11) 99999-9999"]
    ]
    assert (preview.changed_rows, preview.unchanged_rows, len(preview.issues)) == (1, 1, 1)
    pipeline.commit(preview.steps)
    assert pipeline.run().df is preview.result.df


def test_preview_reports_removed_rows_and_stable_ids():
    pipeline = Pipeline(frame(k=["1", "1", "2"]))
    step = make_step("remove_duplicates", columns=["k"])
    preview = build_preview(pipeline, pipeline.with_step(step), step.uid)
    assert preview.removed.tolist() == [3]
    assert preview.result.df.index.tolist() == [2, 4]


def test_dependent_step_is_detected():
    pipeline = Pipeline(frame(a=["x"], b=["y"]))
    rename = make_step("rename_column", column="a", new_name="c")
    trim = make_step("trim", columns=["c"])
    pipeline.commit([rename, trim])
    problems = check_steps(list(pipeline.original.columns), pipeline.without(rename.uid))
    assert problems[0].step.uid == trim.uid
    assert "c" in problems[0].reason
    with pytest.raises(OperationError):
        pipeline.run(pipeline.without(rename.uid))
    assert pipeline.columns_before(trim.uid) == ["c", "b"]
    assert pipeline.source_columns() == {"b": "b", "c": "a"}


def test_disabled_step_is_skipped():
    pipeline = Pipeline(frame(a=[" x "]))
    step = make_step("trim", columns=["a"])
    pipeline.commit([step])
    assert pipeline.run(pipeline.with_toggled(step.uid)).df["a"].tolist() == [" x "]


def test_cancelled_run_raises():
    context = TaskContext()
    context.cancel()
    pipeline = Pipeline(frame(a=[" x "]))
    with pytest.raises(CancelledError):
        pipeline.run([make_step("trim", columns=["a"])], context)


def test_recipe_round_trip_and_validation():
    steps = [make_step("trim", columns=["nome"]), make_step("remove_rows", rows=[3])]
    text, skipped = recipe_to_json("Clientes", steps)
    assert [s.operation for s in skipped] == ["remove_rows"]
    name, loaded = recipe_from_json(text)
    assert name == "Clientes"
    assert loaded[0].params == steps[0].params
    alias = '{"version":1,"name":"x","steps":[{"operation":"trim","column":"nome"}]}'
    assert recipe_from_json(alias)[1][0].params["columns"] == ["nome"]
    for bad in (
        "nada",
        "[]",
        '{"version":2,"steps":[]}',
        '{"version":1,"steps":[{"operation":"__import__"}]}',
        '{"version":1,"steps":[{"operation":"trim","columns":["a"],"code":"x"}]}',
        '{"version":1,"steps":[{"operation":"trim","columns":["a"],"side":"meio"}]}',
        '{"version":1,"steps":[{"operation":"remove_rows","rows":[1]}]}',
    ):
        with pytest.raises(RecipeError):
            recipe_from_json(bad)


def test_every_operation_has_a_unique_label_and_valid_defaults():
    assert len({op.label for op in OPERATIONS.values()}) == len(OPERATIONS)
    for op in OPERATIONS.values():
        for param in op.params:
            if param.kind == "choice":
                assert param.default in param.choices


# --- qualidade ---


def test_type_recommendation():
    from collections import Counter

    def recommend(name, *items):
        return recommend_type(name, Counter(items))

    assert recommend("x", "000123", "001456") == "identifier"
    assert recommend("cpf", "52998224725", "11111111111") == "cpf"
    assert recommend("valor", "R$ 1.250,90", "10,00") == "number"
    assert recommend("cadastro", "31/12/2025", "31/02/2025") == "date"
    assert recommend("obs", "azul", "verde") == "text"
    assert recommend("total", "10", "20") == "integer"
    assert recommend("vazia", None, "") == "empty"


def test_quality_report_counts():
    df = frame(
        cpf=["529.982.247-25", "111.111.111-11", None, "529.982.247-25"],
        data=["31/12/2025", "31/02/2025", "03/04/2025", "31/12/2025"],
        fixo=["1", "1", "1", "1"],
        vazio=[None, "", " ", None],
    )
    report = analyze(df)
    by_name = {c.name: c for c in report.columns}
    assert by_name["cpf"].invalid == 1
    assert (by_name["data"].invalid, by_name["data"].warnings) == (1, 1)
    assert "dia/mês" in by_name["data"].hint
    assert report.constant_columns == ["fixo"]
    assert report.empty_columns == ["vazio"]
    assert by_name["vazio"].blank_kinds == {"nulo": 2, "texto vazio": 1, "apenas espaços": 1}
    assert report.duplicates.groups.index.tolist() == [2, 5]
    assert report.rows == 4


def test_mask_hides_content():
    assert mask_value("529.982.247-25") == "5**.***.***-*5"
    assert mask_value("Ana") == "***"
