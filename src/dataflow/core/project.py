"""Projeto: bases abertas, etapas aplicadas e referência aos arquivos de origem.

O arquivo de projeto guarda caminhos, opções de leitura e regras. Não guarda os dados
importados nem senhas; ao abrir, cada base é relida da origem.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from .pipeline import Pipeline, RecipeError, steps_from_dicts, steps_to_dicts
from .values import empty_issues

PROJECT_VERSION = 1
PROJECT_SUFFIX = ".dataflow"


class ProjectError(Exception):
    pass


@dataclass
class ImportedData:
    """Resultado de uma leitura. ``rejected`` guarda o conteúdo das linhas não importadas."""

    name: str
    df: pd.DataFrame
    source: dict[str, Any]
    issues: pd.DataFrame = field(default_factory=empty_issues)
    rejected: list[tuple[int, str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    truncated: bool = False


class Dataset:
    def __init__(self, data: ImportedData) -> None:
        self.name = data.name
        self.source = data.source
        self.import_issues = data.issues
        self.rejected = data.rejected
        self.notes = data.notes
        self.imported_at = dt.datetime.now().astimezone()
        self.pipeline = Pipeline(data.df)
        self.assigned_types: dict[str, str] = {}

    @property
    def original(self) -> pd.DataFrame:
        return self.pipeline.original

    @property
    def source_path(self) -> Path | None:
        path = self.source.get("path")
        return Path(path) if path else None


def write_atomic(path: Path, write: Any) -> None:
    """Grava num temporário da mesma pasta e só então substitui o destino.

    ``write`` recebe o caminho temporário. Em falha, o destino anterior fica intacto.
    """
    handle, name = tempfile.mkstemp(prefix=".dataflow-", suffix=path.suffix, dir=path.parent)
    os.close(handle)
    temporary = Path(name)
    try:
        write(temporary)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save_project(path: Path, datasets: list[Dataset]) -> None:
    content = {
        "version": PROJECT_VERSION,
        "application": "DataFlow",
        "datasets": [
            {
                "name": d.name,
                "source": d.source,
                "steps": steps_to_dicts(d.pipeline.steps),
                "assigned_types": d.assigned_types,
            }
            for d in datasets
        ],
    }
    text = json.dumps(content, ensure_ascii=False, indent=2)
    write_atomic(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))


def load_project(path: Path) -> list[dict[str, Any]]:
    """Valida o arquivo e devolve as bases descritas, com ``steps`` já convertidas."""
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise ProjectError("O arquivo não é um projeto válido.") from error
    if not isinstance(content, dict) or content.get("application") != "DataFlow":
        raise ProjectError("O arquivo não é um projeto do DataFlow.")
    if content.get("version") != PROJECT_VERSION:
        raise ProjectError(f"Versão de projeto não suportada: {content.get('version')}.")
    entries = []
    for item in content.get("datasets") or []:
        if not isinstance(item, dict) or not isinstance(item.get("source"), dict):
            raise ProjectError("O projeto contém uma base sem origem.")
        try:
            steps = steps_from_dicts(item.get("steps", []))
        except RecipeError as error:
            raise ProjectError(f"Base “{item.get('name')}”: {error}") from error
        assigned = item.get("assigned_types") or {}
        entries.append(
            {
                "name": str(item.get("name", "Base")),
                "source": item["source"],
                "steps": steps,
                "assigned_types": dict(assigned),
            }
        )
    return entries
