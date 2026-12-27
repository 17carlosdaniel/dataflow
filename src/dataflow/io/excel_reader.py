"""Leitura de XLSX com openpyxl em modo somente leitura.

O openpyxl não recalcula fórmulas: ou se lê o último resultado salvo pelo Excel, ou o
texto da fórmula. Fórmulas, mesclas e linhas ocultas são levantadas direto no XML da
aba, porque o modo somente leitura não as expõe.
"""

from __future__ import annotations

import datetime as dt
import re
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.utils.exceptions import InvalidFileException

from ..core.project import ImportedData
from ..core.tasks import TaskContext
from ..core.values import INFO, WARNING, make_issues
from .common import FileError, build_frame, describe_os_error, unique_headers

DEFAULTS: dict[str, Any] = {
    "sheet": None,
    "header_row": 1,
    "skip_rows": 0,
    "formulas": "result",
    "skip_hidden": False,
    "fill_merged": False,
    "empty_as_null": True,
    "null_markers": [],
    "columns": None,
}
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_ZERO_PADDED = re.compile(r"^0{2,}$")


def _open(path: Path) -> Any:
    try:
        return load_workbook(path, read_only=True, data_only=True, keep_links=False)
    except OSError as error:
        raise FileError(describe_os_error(error, path)) from error
    except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError) as error:
        raise FileError(
            "O arquivo não é um XLSX válido. Arquivos XLS, XLSB ou protegidos por senha precisam "
            "ser salvos como XLSX antes."
        ) from error


def list_sheets(path: Path) -> list[str]:
    workbook = _open(path)
    try:
        return [sheet.title for sheet in workbook.worksheets]
    finally:
        workbook.close()


@dataclass
class _Layout:
    formulas: dict[tuple[int, int], str] = field(default_factory=dict)
    merged: list[str] = field(default_factory=list)
    hidden_rows: set[int] = field(default_factory=set)


def _inspect(sheet: Any, last_row: int | None, context: TaskContext) -> _Layout:
    layout = _Layout()
    row_number = 0
    column = 0
    with sheet._get_source() as stream:
        for event, element in ElementTree.iterparse(stream, events=("start", "end")):
            tag = element.tag
            if event == "start":
                if tag == f"{_NS}row":
                    row_number = int(element.get("r", row_number + 1))
                    column = 0
                    if row_number % 5000 == 0:
                        context.check()
                    if element.get("hidden") in ("1", "true"):
                        layout.hidden_rows.add(row_number)
                    if last_row is not None and row_number > last_row:
                        break
                elif tag == f"{_NS}c":
                    reference = element.get("r")
                    column = range_boundaries(reference)[0] if reference else column + 1
            elif tag == f"{_NS}f":
                text = element.text or ""
                layout.formulas[(row_number, column)] = (
                    f"={text}" if text else "(fórmula compartilhada)"
                )
            elif tag == f"{_NS}mergeCell":
                layout.merged.append(element.get("ref", ""))
            elif tag == f"{_NS}row":
                element.clear()
    return layout


def _cell_value(cell: Any) -> tuple[Any, str | None]:
    """Valor Python e, se houver, uma observação sobre a formatação."""
    value = cell.value
    if value is None or isinstance(value, (str, bool)):
        return value, None
    if isinstance(value, dt.datetime):
        shown = (cell.number_format or "").lower()
        if value.time() == dt.time() and "h" not in shown:
            return value.date(), None
        return value, None
    if isinstance(value, (dt.time, dt.timedelta)):
        return str(value), None
    number_format = cell.number_format or ""
    if isinstance(value, int) and _ZERO_PADDED.match(number_format):
        return str(value).zfill(len(number_format)), "zeros"
    if isinstance(value, float):
        value = Decimal(repr(value))
    if abs(value) >= 10**15:
        return value, "precision"
    return value, None


def read_excel(
    source: dict[str, Any], limit: int | None = None, context: TaskContext | None = None
) -> ImportedData:
    path = Path(source["path"])
    options = DEFAULTS | {k: v for k, v in source.items() if k in DEFAULTS}
    context = context or TaskContext()
    workbook = _open(path)
    try:
        titles = [sheet.title for sheet in workbook.worksheets]
        title = options["sheet"] or (titles[0] if titles else None)
        if title not in titles:
            raise FileError(f"A planilha “{title}” não existe no arquivo.")
        return _read(workbook[title], path, source, options, limit, context)
    except (ElementTree.ParseError, zipfile.BadZipFile) as error:
        raise FileError("A planilha está corrompida e não pôde ser lida.") from error
    finally:
        workbook.close()


def _read(
    sheet: Any,
    path: Path,
    source: dict[str, Any],
    options: dict[str, Any],
    limit: int | None,
    context: TaskContext,
) -> ImportedData:
    header_row, skip = options["header_row"], options["skip_rows"]
    last_row = header_row + skip + limit + 1 if limit is not None else None
    layout = _inspect(sheet, last_row, context)
    use_formula_text = options["formulas"] == "text"
    markers = set(options["null_markers"])
    if options["empty_as_null"]:
        markers.add("")

    fills: dict[tuple[int, int], tuple[int, int]] = {}
    if options["fill_merged"]:
        for reference in layout.merged:
            left, top, right, bottom = range_boundaries(reference)
            for row in range(top, bottom + 1):
                for column in range(left, right + 1):
                    if (row, column) != (top, left):
                        fills[(row, column)] = (top, left)
    anchors = set(fills.values())
    anchor_values: dict[tuple[int, int], Any] = {}

    header: list[Any] | None = None
    rows: list[list[Any]] = []
    numbers: list[int] = []
    problems: list[tuple] = []
    observations: list[tuple[int, int, str, Any]] = []
    blank_rows: list[int] = []
    hidden_skipped = hidden_kept = ignored = 0
    truncated = False
    sheet.reset_dimensions()
    total = sheet.max_row or 0

    for row_number, cells in enumerate(sheet.iter_rows(), start=1):
        if row_number % 2000 == 0:
            context.progress(row_number, total, f"{row_number:n} linhas lidas")
        if row_number < header_row:
            ignored += 1
            continue
        if row_number == header_row:
            header = [cell.value for cell in cells]
            continue
        if skip:
            skip -= 1
            ignored += 1
            continue
        if row_number in layout.hidden_rows:
            if options["skip_hidden"]:
                hidden_skipped += 1
                continue
            hidden_kept += 1
        values = []
        for position, cell in enumerate(cells, start=1):
            spot = (row_number, position)
            value, remark = _cell_value(cell)
            formula = layout.formulas.get(spot)
            if formula and use_formula_text:
                value = formula
            elif formula and value is None:
                remark = "formula"
            elif cell.data_type == "e":
                remark = "error"
            if spot in anchors:
                anchor_values[spot] = value
            elif value is None and spot in fills:
                value = anchor_values.get(fills[spot])
            if remark:
                observations.append((row_number, position, remark, formula or value))
            values.append(None if isinstance(value, str) and value in markers else value)
        if all(value is None for value in values) and not any(
            r == row_number for r, *_ in observations[-len(values) :]
        ):
            blank_rows.append(row_number)
            continue
        if limit is not None and len(rows) >= limit:
            truncated = True
            break
        rows.append(values)
        numbers.append(row_number)

    while blank_rows and (not numbers or blank_rows[-1] > numbers[-1]):
        blank_rows.pop()
    width = max([len(header or []), *(len(r) for r in rows)], default=0)
    if not width:
        raise FileError("A planilha está vazia.")
    while (
        width > 1
        and (len(header or []) < width or (header or [])[width - 1] is None)
        and all(len(r) < width or r[width - 1] is None for r in rows)
    ):
        width -= 1
    if header_row:
        raw_names = [*(header or []), *[None] * width][:width]
    else:
        raw_names = [f"coluna_{get_column_letter(i)}" for i in range(1, width + 1)]
    names, notes = unique_headers(raw_names)
    rows = [[*r, *[None] * (width - len(r))][:width] for r in rows]

    reasons = {
        "zeros": (
            "Formatação do Excel",
            INFO,
            "Número exibido com zeros à esquerda; importado como "
            "texto, igual ao que aparece na planilha",
        ),
        "precision": (
            "Precisão do Excel",
            WARNING,
            "Número com 16 dígitos ou mais: o Excel guarda só 15 e pode ter alterado o final",
        ),
        "formula": (
            "Fórmula sem resultado",
            WARNING,
            "O arquivo não guarda o resultado desta fórmula; abra e salve no Excel",
        ),
        "error": ("Erro do Excel", WARNING, "A célula contém um erro do Excel"),
    }
    for row, position, remark, value in observations:
        category, severity, reason = reasons[remark]
        if position <= width:
            problems.append((row, names[position - 1], category, severity, reason, value, ""))

    if layout.formulas:
        mode = "o texto das fórmulas" if use_formula_text else "o último resultado salvo"
        notes.append(f"{len(layout.formulas)} células com fórmula: importado {mode}.")
    if layout.merged:
        action = (
            "valor repetido em todas"
            if options["fill_merged"]
            else ("valor só na primeira célula de cada grupo")
        )
        shown = ", ".join(layout.merged[:5]) + ("…" if len(layout.merged) > 5 else "")
        notes.append(f"{len(layout.merged)} áreas mescladas ({shown}): {action}.")
    if hidden_kept:
        notes.append(f"{hidden_kept} linhas ocultas foram incluídas.")
    if hidden_skipped:
        notes.append(f"{hidden_skipped} linhas ocultas foram ignoradas conforme configurado.")
    if ignored:
        notes.append(f"{ignored} linhas iniciais ignoradas conforme configurado.")
    if blank_rows:
        notes.append(f"{len(blank_rows)} linhas totalmente vazias não foram importadas.")

    df = build_frame(names, rows, numbers, options["columns"])
    kept = set(df.columns)
    return ImportedData(
        f"{path.stem} · {sheet.title}",
        df,
        {**source, "sheet": sheet.title},
        issues=make_issues([p for p in problems if p[1] in kept]),
        notes=notes,
        truncated=truncated,
    )
