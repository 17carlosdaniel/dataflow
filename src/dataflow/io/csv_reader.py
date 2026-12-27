"""Leitura de CSV.

Usa o módulo ``csv`` em vez de ``pandas.read_csv`` por três garantias que o segundo não
dá em conjunto: número da linha de cada registro, conteúdo das linhas rejeitadas e
nenhuma conversão implícita de NA, zeros à esquerda ou números.
"""

from __future__ import annotations

import codecs
import csv
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ..core.project import ImportedData
from ..core.tasks import TaskContext
from .common import FileError, build_frame, describe_os_error, unique_headers

ENCODINGS = {
    "utf-8": "UTF-8",
    "utf-8-sig": "UTF-8 com BOM",
    "cp1252": "Windows-1252",
    "latin-1": "ISO-8859-1 (Latin-1)",
    "utf-16": "UTF-16",
    "cp850": "MS-DOS (CP850)",
}
DELIMITERS = {",": "Vírgula", ";": "Ponto e vírgula", "\t": "Tabulação", "|": "Barra vertical"}
DEFAULTS: dict[str, Any] = {
    "encoding": "utf-8",
    "delimiter": ",",
    "quote": '"',
    "header_row": 1,
    "skip_rows": 0,
    "empty_as_null": True,
    "null_markers": [],
    "bad_rows": "reject",
    "columns": None,
}
EXTRA_COLUMN = "campos_excedentes"

csv.field_size_limit(min(sys.maxsize, 2**31 - 1))


def detect_encoding(path: Path) -> str:
    """BOM; depois UTF-8 válido no arquivo inteiro; senão Windows-1252."""
    with path.open("rb") as stream:
        start = stream.read(4)
        if start.startswith(codecs.BOM_UTF8):
            return "utf-8-sig"
        if start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return "utf-16"
        stream.seek(0)
        utf8 = codecs.getincrementaldecoder("utf-8")()
        cp1252 = codecs.getincrementaldecoder("cp1252")()
        utf8_ok = cp1252_ok = True
        while chunk := stream.read(1 << 20):
            if utf8_ok:
                try:
                    utf8.decode(chunk)
                except UnicodeDecodeError:
                    utf8_ok = False
            if cp1252_ok:
                try:
                    cp1252.decode(chunk)
                except UnicodeDecodeError:
                    cp1252_ok = False
        if utf8_ok:
            try:
                utf8.decode(b"", final=True)
                return "utf-8"
            except UnicodeDecodeError:
                pass
        return "cp1252" if cp1252_ok else "latin-1"


def detect_delimiter(path: Path, encoding: str) -> str:
    """Escolhe o separador que divide as primeiras linhas de modo mais regular."""
    with path.open(encoding=encoding, errors="replace", newline="") as stream:
        sample = [line for _, line in zip(range(60), stream, strict=False)]
    best, best_score = ",", 0.0
    for delimiter in DELIMITERS:
        try:
            widths = [len(row) for row in csv.reader(sample, delimiter=delimiter) if row]
        except csv.Error:
            continue
        if not widths:
            continue
        width, count = Counter(widths).most_common(1)[0]
        score = count / len(widths) * min(width - 1, 10)
        if score > best_score:
            best, best_score = delimiter, score
    return best


def detect_options(path: Path) -> dict[str, Any]:
    try:
        encoding = detect_encoding(path)
        return DEFAULTS | {"encoding": encoding, "delimiter": detect_delimiter(path, encoding)}
    except OSError as error:
        raise FileError(describe_os_error(error, path)) from error


def _locate_decode_error(path: Path, encoding: str) -> str:
    with path.open("rb") as stream:
        for number, line in enumerate(stream, start=1):
            try:
                line.decode(encoding)
            except UnicodeDecodeError as error:
                return f"linha {number}, byte 0x{line[error.start]:02X}"
    return "posição não identificada"


def read_csv(
    source: dict[str, Any], limit: int | None = None, context: TaskContext | None = None
) -> ImportedData:
    path = Path(source["path"])
    options = DEFAULTS | {k: v for k, v in source.items() if k in DEFAULTS}
    context = context or TaskContext()
    if len(options["delimiter"]) != 1 or options["delimiter"] in "\r\n":
        raise FileError("O separador deve ter exatamente um caractere.")
    if options["quote"] and (
        len(options["quote"]) != 1 or options["quote"] == options["delimiter"]
    ):
        raise FileError("O delimitador de texto deve ser um caractere diferente do separador.")
    try:
        if path.stat().st_size == 0:
            raise FileError("O arquivo está vazio.")
        with path.open(encoding=options["encoding"], newline="") as stream:
            return _read(stream, path, source, options, limit, context)
    except UnicodeError as error:
        where = _locate_decode_error(path, options["encoding"])
        raise FileError(
            f"O arquivo não corresponde à codificação {ENCODINGS.get(options['encoding'])} "
            f"({where}). Escolha outra codificação."
        ) from error
    except OSError as error:
        raise FileError(describe_os_error(error, path)) from error


def _read(
    stream: Any,
    path: Path,
    source: dict[str, Any],
    options: dict[str, Any],
    limit: int | None,
    context: TaskContext,
) -> ImportedData:
    raw_lines: list[str] = []

    def lines() -> Iterator[str]:
        for line in stream:
            raw_lines.append(line)
            yield line

    quoting = (
        {"quotechar": options["quote"]}
        if options["quote"]
        else {"quoting": csv.QUOTE_NONE, "quotechar": None}
    )
    reader = csv.reader(lines(), delimiter=options["delimiter"], strict=True, **quoting)
    size = path.stat().st_size

    header_row, skip = options["header_row"], options["skip_rows"]
    names: list[str] = []
    notes: list[str] = []
    rows: list[list[str]] = []
    numbers: list[int] = []
    rejected: list[tuple[int, str, str]] = []
    extras: dict[int, str] = {}
    short_rows = 0
    blank_lines: list[int] = []
    ignored = 0
    truncated = False
    keep_bad = options["bad_rows"] == "keep"
    delimiter = options["delimiter"]
    end = 0

    while True:
        line_number = end + 1
        raw_lines.clear()
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as error:
            end = reader.line_num
            unfinished = "end of data" in str(error)
            reason = (
                f"Aspas abertas e não fechadas: o texto da linha {line_number} até a {end} "
                "não pôde ser separado em registros"
                if unfinished
                else "Texto após o fechamento das aspas"
            )
            if line_number == header_row:
                raise FileError(f"Cabeçalho inválido na linha {line_number}: {reason}.") from error
            rejected.append((line_number, reason, "".join(raw_lines).rstrip("\r\n")))
            continue
        end = reader.line_num
        if line_number < header_row:
            ignored += 1
            continue
        if line_number == header_row or (not names and header_row):
            names, header_notes = unique_headers(row)
            notes += header_notes
            continue
        if skip:
            skip -= 1
            ignored += 1
            continue
        if not row:
            blank_lines.append(line_number)
            continue
        if not names:
            names = [f"coluna_{i}" for i in range(1, len(row) + 1)]
        if len(row) != len(names):
            if not keep_bad:
                rejected.append(
                    (
                        line_number,
                        f"{len(row)} campos (esperado: {len(names)})",
                        "".join(raw_lines).rstrip("\r\n"),
                    )
                )
                continue
            if len(row) > len(names):
                extras[line_number] = delimiter.join(row[len(names) :])
                row = row[: len(names)]
            else:
                short_rows += 1
                row = row + [None] * (len(names) - len(row))
        if limit is not None and len(rows) >= limit:
            truncated = True
            break
        rows.append(row)
        numbers.append(line_number)
        if len(rows) % 20_000 == 0:
            position = stream.buffer.tell()
            context.progress(min(position, size), size, f"{len(rows):n} registros lidos")

    if not names:
        raise FileError("Nenhum cabeçalho ou registro encontrado com as opções escolhidas.")
    if extras:
        if EXTRA_COLUMN in names:
            raise FileError(
                f"O arquivo já tem uma coluna “{EXTRA_COLUMN}”; use a opção de rejeitar."
            )
        names = [*names, EXTRA_COLUMN]
        rows = [[*row, extras.get(number)] for row, number in zip(rows, numbers, strict=True)]
        notes.append(
            f"{len(extras)} linhas com campos a mais: o excedente foi para “{EXTRA_COLUMN}”."
        )
    if short_rows:
        notes.append(f"{short_rows} linhas com campos a menos foram completadas com nulo.")
    if ignored:
        notes.append(f"{ignored} linhas iniciais ignoradas conforme configurado.")
    if blank_lines:
        shown = ", ".join(map(str, blank_lines[:10])) + ("…" if len(blank_lines) > 10 else "")
        notes.append(f"{len(blank_lines)} linhas em branco sem conteúdo (linhas {shown}).")

    df = build_frame(names, rows, numbers, options["columns"])
    del rows
    markers = set(options["null_markers"])
    if options["empty_as_null"]:
        markers.add("")
    if markers:
        for name in df.columns:
            df[name] = df[name].where(~df[name].isin(markers), None).astype(object)
        named = sorted(m for m in markers if m)
        if named:
            notes.append("Marcadores lidos como nulo: " + ", ".join(named))
    context.check()
    return ImportedData(
        path.stem, df, dict(source), rejected=rejected, notes=notes, truncated=truncated
    )
