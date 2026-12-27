"""Ponto único para reconhecer e ler arquivos de dados."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core.project import ImportedData
from ..core.tasks import TaskContext
from .common import FileError
from .csv_reader import detect_options, read_csv
from .excel_reader import list_sheets, read_excel
from .json_reader import find_record_paths, is_json_lines, read_json

KINDS = {
    ".csv": "csv",
    ".txt": "csv",
    ".tsv": "csv",
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".json": "json",
    ".jsonl": "json",
    ".ndjson": "json",
}
SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
FILE_FILTER = (
    "Dados suportados (*.csv *.txt *.tsv *.xlsx *.xlsm *.json *.jsonl *.ndjson);;"
    "CSV e texto (*.csv *.txt *.tsv);;Excel (*.xlsx *.xlsm);;JSON (*.json *.jsonl *.ndjson)"
)
_READERS = {"csv": read_csv, "xlsx": read_excel, "json": read_json}


def initial_source(path: Path) -> dict[str, Any]:
    """Opções detectadas para um arquivo. São ponto de partida: a prévia deve ser conferida."""
    kind = KINDS.get(path.suffix.lower())
    if kind is None:
        raise FileError(f"Formato não suportado: {path.suffix or path.name}")
    source: dict[str, Any] = {"kind": kind, "path": str(path)}
    if kind == "csv":
        source |= detect_options(path)
    elif kind == "xlsx":
        sheets = list_sheets(path)
        if not sheets:
            raise FileError("O arquivo não tem planilhas de dados.")
        source["sheet"] = sheets[0]
    else:
        source["lines"] = is_json_lines(path)
        if not source["lines"]:
            paths = find_record_paths(path)
            source["path_to_records"] = paths[0][0] if paths else ""
    return source


def read_file(
    source: dict[str, Any], limit: int | None = None, context: TaskContext | None = None
) -> ImportedData:
    reader = _READERS.get(source.get("kind", ""))
    if reader is None:
        raise FileError(f"Tipo de origem desconhecido: {source.get('kind')}")
    return reader(source, limit, context)
