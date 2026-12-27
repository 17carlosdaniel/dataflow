import datetime as dt
from decimal import Decimal

import pandas as pd
import pytest

from dataflow.core.selection import Condition, select_rows
from dataflow.core.tasks import CancelledError, TaskContext
from dataflow.core.values import frame_from_columns


@pytest.fixture
def table():
    return frame_from_columns(
        {
            "nome": ["Ávila", "bruno", None, "Carla", ""],
            "valor": ["R$ 1.250,90", "90", Decimal("300"), "abc", None],
            "data": ["10/02/2024", dt.date(2023, 5, 1), "31/02/2025", None, "01/01/2025"],
        },
        pd.Index([2, 3, 4, 5, 6]),
    )


def rows(table, *conditions, **options):
    return table.index[select_rows(table, conditions=conditions, **options)].tolist()


def test_search_covers_every_column_and_ignores_case(table):
    assert rows(table, search="BRUNO") == [3]
    assert rows(table, search="2023") == [3]
    assert rows(table, search="inexistente") == []


@pytest.mark.parametrize(
    ("operator", "value", "expected"),
    [
        ("contains", "r", [3, 5]),
        ("not_contains", "r", [2, 4, 6]),
        ("equals", "BRUNO", [3]),
        ("starts", "ca", [5]),
        ("blank", "", [4, 6]),
        ("filled", "", [2, 3, 5]),
    ],
)
def test_text_operators(table, operator, value, expected):
    assert rows(table, Condition("nome", operator, value)) == expected


def test_order_operators_compare_numbers_and_dates_not_text(table):
    assert rows(table, Condition("valor", "greater", "100")) == [2, 4]
    assert rows(table, Condition("valor", "less", "100")) == [3]
    assert rows(table, Condition("data", "greater", "31/12/2023")) == [2, 6]


def test_conditions_are_combined_and_unknown_columns_ignored(table):
    found = rows(table, Condition("nome", "filled"), Condition("valor", "greater", "100"))
    assert found == [2]
    assert rows(table, Condition("sumiu", "filled")) == [2, 3, 4, 5, 6]


def test_sort_keeps_blanks_last_in_both_directions(table):
    assert rows(table, sort_column="nome") == [3, 5, 2, 4, 6]
    assert rows(table, sort_column="nome", descending=True) == [2, 5, 3, 4, 6]


def test_selection_never_changes_the_data(table):
    before = table.copy(deep=True)
    rows(table, Condition("valor", "greater", "1"), search="a", sort_column="valor")
    pd.testing.assert_frame_equal(table, before)


def test_selection_can_be_cancelled(table):
    context = TaskContext()
    context.cancel()
    with pytest.raises(CancelledError):
        select_rows(table, search="a", context=context)


def test_labels_are_readable():
    assert Condition("valor", "greater", "10").label == "valor maior que “10”"
    assert Condition("valor", "blank").label == "valor está vazio"
