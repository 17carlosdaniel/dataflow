"""Exportação para CSV, XLSX e JSON com gravação atômica."""

from __future__ import annotations

import csv
import datetime as dt
import json
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from ..core.project import write_atomic
from ..core.tasks import TaskContext
from ..core.values import format_value, is_null
from .common import FileError, describe_os_error

EXCEL_MAX_ROWS = 1_048_576
EXCEL_MAX_COLUMNS = 16_384
EXCEL_MAX_TEXT = 32_767
_BATCH = 5000

DATE_FORMATS = {"iso": "AAAA-MM-DD", "br": "DD/MM/AAAA"}
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_HARMLESS = re.compile(r"^[+-]?[\d\s().,\-]*\d[\d\s().,]*$")


@dataclass
class ExportOptions:
    columns: list[str] | None = None
    encoding: str = "utf-8-sig"
    delimiter: str = ";"
    decimal_separator: str = ","
    date_format: str = "iso"
    null_text: str = ""
    protect_formulas: bool = True
    json_lines: bool = False


@dataclass
class ExportResult:
    path: Path
    rows: int
    notes: list[str] = field(default_factory=list)


def is_formula_like(text: str) -> bool:
    """Texto que uma planilha interpretaria como fórmula ao abrir um CSV."""
    return text.startswith(_FORMULA_START) and not _HARMLESS.match(text)


def _format_date(value: Any, style: str) -> str:
    if style == "iso":
        return format_value(value)
    text = f"{value.day:02d}/{value.month:02d}/{value.year:04d}"
    if isinstance(value, dt.datetime):
        text += f" {value.timetz().isoformat()}"
    return text


def _select(df: pd.DataFrame, options: ExportOptions) -> pd.DataFrame:
    if options.columns is None:
        return df
    if not options.columns:
        raise FileError("Selecione ao menos uma coluna para exportar.")
    return df[options.columns]


def _check_target(path: Path, protected: Iterable[Path]) -> None:
    for source in protected:
        try:
            same = path.exists() and source.exists() and path.samefile(source)
        except OSError:
            same = path == source
        if same:
            raise FileError(
                "O destino é um arquivo de origem deste projeto. Escolha outro nome: "
                "os originais não são sobrescritos."
            )


def _write(path: Path, protected: Iterable[Path], write: Callable[[Path], None]) -> None:
    _check_target(path, protected)
    try:
        write_atomic(path, write)
    except OSError as error:
        raise FileError(describe_os_error(error, path)) from error


def _rows(df: pd.DataFrame, context: TaskContext) -> Iterator[tuple]:
    total = len(df)
    for start in range(0, total, _BATCH):
        context.progress(start, total, f"{start:n} de {total:n} registros gravados")
        block = df.iloc[start : start + _BATCH]
        yield from zip(*(block.iloc[:, i].tolist() for i in range(block.shape[1])), strict=True)


def export_csv(
    df: pd.DataFrame,
    path: Path,
    options: ExportOptions,
    protected: Iterable[Path] = (),
    context: TaskContext | None = None,
) -> ExportResult:
    context = context or TaskContext()
    df = _select(df, options)
    notes: list[str] = []
    protected_cells = 0

    def cell(value: Any) -> str:
        nonlocal protected_cells
        if type(value) is str:
            if options.protect_formulas and is_formula_like(value):
                protected_cells += 1
                return "'" + value
            return value
        if is_null(value):
            return options.null_text
        if isinstance(value, dt.date):
            return _format_date(value, options.date_format)
        if isinstance(value, Decimal):
            return format_value(value).replace(".", options.decimal_separator)
        return format_value(value)

    def write(temporary: Path) -> None:
        with temporary.open("w", encoding=options.encoding, newline="") as stream:
            writer = csv.writer(stream, delimiter=options.delimiter)
            writer.writerow([cell(name) for name in df.columns])
            writer.writerows([cell(v) for v in row] for row in _rows(df, context))

    try:
        _write(path, protected, write)
    except UnicodeEncodeError as error:
        raise FileError(
            f"O caractere “{error.object[error.start]}” não existe na codificação escolhida. "
            "Use UTF-8 para não perder conteúdo."
        ) from error
    if protected_cells:
        notes.append(
            f"{protected_cells} células iniciadas por = + - @ receberam um apóstrofo para "
            "não serem executadas como fórmula."
        )
    return ExportResult(path, len(df), notes)


def export_json(
    df: pd.DataFrame,
    path: Path,
    options: ExportOptions,
    protected: Iterable[Path] = (),
    context: TaskContext | None = None,
) -> ExportResult:
    context = context or TaskContext()
    df = _select(df, options)

    def literal(value: Any) -> str:
        if is_null(value):
            return "null"
        if isinstance(value, bool):
            return "true" if value else "false"
        # O módulo json só escreveria Decimal passando por float; aqui os dígitos são mantidos.
        if isinstance(value, (int, Decimal)):
            return format_value(value)
        if isinstance(value, dt.date):
            return json.dumps(_format_date(value, options.date_format))
        return json.dumps(
            value if isinstance(value, (str, float)) else str(value), ensure_ascii=False
        )

    names = [json.dumps(str(name), ensure_ascii=False) for name in df.columns]

    def write(temporary: Path) -> None:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            first = True
            if not options.json_lines:
                stream.write("[")
            for row in _rows(df, context):
                body = ", ".join(f"{n}: {literal(v)}" for n, v in zip(names, row, strict=True))
                if options.json_lines:
                    stream.write(f"{{{body}}}\n")
                else:
                    stream.write(f"{'' if first else ','}\n  {{{body}}}")
                first = False
            if not options.json_lines:
                stream.write("\n]\n")

    _write(path, protected, write)
    return ExportResult(path, len(df))


def export_xlsx(
    sheets: dict[str, pd.DataFrame],
    path: Path,
    options: ExportOptions,
    protected: Iterable[Path] = (),
    context: TaskContext | None = None,
) -> ExportResult:
    """Grava uma ou mais tabelas. Texto é sempre gravado como texto, nunca como fórmula."""
    context = context or TaskContext()
    selected = {name: _select(df, options) for name, df in sheets.items()}
    for name, df in selected.items():
        if len(df) + 1 > EXCEL_MAX_ROWS or len(df.columns) > EXCEL_MAX_COLUMNS:
            raise FileError(
                f"“{name}” tem {len(df)} registros e {len(df.columns)} colunas; o Excel "
                f"aceita até {EXCEL_MAX_ROWS - 1} registros e {EXCEL_MAX_COLUMNS} "
                "colunas. Exporte em CSV ou divida a base."
            )
    long_numbers = zoned = 0
    bold = Font(bold=True)

    def write(temporary: Path) -> None:
        workbook = Workbook(write_only=True)
        try:
            fill(workbook)
            workbook.save(temporary)
        except BaseException:
            # O openpyxl só apagaria estes temporários, que contêm dados, ao encerrar o programa.
            for sheet in workbook.worksheets:
                sheet.close()
                sheet._writer.cleanup()
            raise

    def fill(workbook: Workbook) -> None:
        nonlocal long_numbers, zoned
        for title, df in selected.items():
            sheet = workbook.create_sheet(re.sub(r"[\[\]:*?/\\]", " ", title)[:31] or "Dados")
            sheet.freeze_panes = "A2"
            for position, name in enumerate(df.columns, start=1):
                sheet.column_dimensions[get_column_letter(position)].width = min(
                    max(len(str(name)) + 4, 14), 40
                )

            def text_cell(text: str, sheet: Any = sheet) -> Any:
                cell = WriteOnlyCell(sheet, value=text)
                cell.data_type = "s"
                return cell

            header = []
            for name in df.columns:
                cell = text_cell(str(name))
                cell.font = bold
                header.append(cell)
            sheet.append(header)
            row_ids = iter(df.index.tolist())
            for row in _rows(df, context):
                row_id = next(row_ids)
                output = []
                for name, value in zip(df.columns, row, strict=True):
                    if type(value) is str:
                        if len(value) > EXCEL_MAX_TEXT:
                            raise FileError(
                                f"Registro {row_id}, coluna “{name}”: texto com {len(value)} "
                                f"caracteres; o Excel aceita {EXCEL_MAX_TEXT}. Nada foi truncado."
                            )
                        if ILLEGAL_CHARACTERS_RE.search(value):
                            raise FileError(
                                f"Registro {row_id}, coluna “{name}”: contém caractere "
                                "de controle que o Excel não aceita."
                            )
                        value = text_cell(value) if value[:1] in ("=", "#") else value
                    elif is_null(value):
                        value = options.null_text or None
                    elif isinstance(value, (int, Decimal)) and not isinstance(value, bool):
                        if len(Decimal(value).as_tuple().digits) > 15:
                            long_numbers += 1
                            value = text_cell(format_value(value))
                    elif isinstance(value, dt.datetime) and value.tzinfo:
                        zoned += 1
                        value = value.isoformat()
                    elif isinstance(value, dt.date):
                        cell = WriteOnlyCell(sheet, value=value)
                        date = "dd/mm/yyyy" if options.date_format == "br" else "yyyy-mm-dd"
                        cell.number_format = (
                            f"{date} hh:mm:ss" if isinstance(value, dt.datetime) else date
                        )
                        value = cell
                    output.append(value)
                sheet.append(output)

    try:
        _write(path, protected, write)
    except ValueError as error:
        raise FileError(f"O Excel não representa um dos valores: {error}") from error
    notes = []
    if long_numbers:
        notes.append(
            f"{long_numbers} números com mais de 15 dígitos foram gravados como texto para "
            "não perder precisão."
        )
    if zoned:
        notes.append(f"{zoned} datas com fuso foram gravadas como texto; o Excel não guarda fuso.")
    return ExportResult(path, sum(len(df) for df in selected.values()), notes)


def export_table(
    df: pd.DataFrame,
    path: Path,
    options: ExportOptions | None = None,
    protected: Iterable[Path] = (),
    context: TaskContext | None = None,
    title: str = "Dados",
) -> ExportResult:
    """Escolhe o formato pela extensão do arquivo."""
    options = options or ExportOptions()
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return export_csv(df, path, options, protected, context)
    if suffix == ".xlsx":
        return export_xlsx({title: df}, path, options, protected, context)
    if suffix in (".json", ".jsonl"):
        options.json_lines = suffix == ".jsonl"
        return export_json(df, path, options, protected, context)
    raise FileError(f"Formato não suportado: {suffix or 'sem extensão'}")
