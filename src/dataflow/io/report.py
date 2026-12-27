"""Relatórios de inconsistências e de comparação em CSV, XLSX ou JSON."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pandas as pd

from ..core.compare import Comparison
from ..core.pipeline import PipelineResult
from ..core.project import Dataset, write_atomic
from ..core.quality import TYPE_LABELS, QualityReport
from ..core.tasks import TaskContext
from ..core.values import format_value, frame_from_columns, join_issues, mask_value
from ..database.migration import MODES, MigrationPlan, MigrationResult
from .common import FileError, describe_os_error
from .writers import ExportOptions, ExportResult, _check_target, export_csv, export_xlsx

VALUE_POLICIES = {
    "mask": "Mascarar valores",
    "hide": "Omitir valores",
    "full": "Incluir valores completos",
}


def _table(headers: list[str], rows: Iterable[tuple]) -> pd.DataFrame:
    rows = list(rows)
    data = zip(*rows, strict=True) if rows else [[] for _ in headers]
    return frame_from_columns(dict(zip(headers, data, strict=True)), pd.RangeIndex(len(rows)))


def _apply_policy(value: Any, policy: str) -> str | None:
    if policy == "hide" or value is None:
        return None
    return mask_value(value) if policy == "mask" else format_value(value)


def issues_table(issues: pd.DataFrame, policy: str) -> pd.DataFrame:
    return _table(
        ["Registro", "Coluna", "Categoria", "Gravidade", "Motivo", "Valor", "Sugestão"],
        (
            (row, column, category, severity, reason, _apply_policy(value, policy), hint)
            for row, column, category, severity, reason, value, hint in issues.itertuples(
                index=False, name=None
            )
        ),
    )


def build_report(
    dataset: Dataset,
    result: PipelineResult,
    quality: QualityReport,
    policy: str = "mask",
    severities: Iterable[str] | None = None,
    categories: Iterable[str] | None = None,
    migration: tuple[MigrationPlan, MigrationResult] | None = None,
) -> dict[str, pd.DataFrame]:
    issues = join_issues([dataset.import_issues, result.issues, quality.issues])
    issues = issues.drop_duplicates(subset=["row", "column", "category", "reason"])
    if severities is not None:
        issues = issues[issues["severity"].isin(list(severities))]
    if categories is not None:
        issues = issues[issues["category"].isin(list(categories))]

    failed_conversions = sum(
        len(r.issues) for r in result.reports if r.step.operation.startswith("convert_")
    )
    summary: list[tuple[str, Any]] = [
        ("Base", dataset.name),
        ("Importada em", dataset.imported_at.strftime("%d/%m/%Y %H:%M:%S")),
        ("Processada em", dt.datetime.now().strftime("%d/%m/%Y %H:%M:%S")),
        ("Registros na origem", len(dataset.original)),
        ("Linhas rejeitadas na importação", len(dataset.rejected)),
        ("Registros após os tratamentos", quality.rows),
        ("Colunas", len(quality.columns)),
        ("Campos vazios", quality.blank_cells),
        ("Valores inválidos", quality.invalid_cells),
        ("Valores com aviso", quality.warning_cells),
        ("Grupos de linhas duplicadas", quality.duplicates.group_count),
        ("Registros excedentes", quality.duplicates.surplus_count),
        ("Conversões malsucedidas", failed_conversions),
        ("Inconsistências listadas", len(issues)),
    ]
    sheets = {
        "Resumo": _table(["Item", "Valor"], summary),
        "Colunas": _table(
            [
                "Coluna",
                "Tipo atual",
                "Tipo recomendado",
                "Vazios",
                "% preenchido",
                "Distintos",
                "Inválidos",
                "Avisos",
                "Menor comprimento",
                "Maior comprimento",
            ],
            (
                (
                    c.name,
                    TYPE_LABELS[c.stored],
                    TYPE_LABELS[c.recommended],
                    c.blank,
                    f"{c.filled_percent:.1f}",
                    c.distinct,
                    c.invalid,
                    c.warnings,
                    c.min_length,
                    c.max_length,
                )
                for c in quality.columns
            ),
        ),
        "Inconsistências": issues_table(issues, policy),
        "Transformações": _table(
            ["Etapa", "Operação", "Situação", "Inconsistências", "Observação"],
            _step_rows(dataset, result),
        ),
        "Linhas rejeitadas": _table(
            ["Linha", "Motivo", "Conteúdo"],
            ((n, reason, _apply_policy(text, policy)) for n, reason, text in dataset.rejected),
        ),
    }
    if migration:
        plan, outcome = migration
        sheets["Migração"] = _table(
            ["Item", "Valor"],
            [
                ("Tabela", ".".join(filter(None, [plan.schema, plan.table]))),
                ("Modo", MODES[plan.mode]),
                ("Transação", "Atômica" if plan.atomic else f"Por lotes de {plan.batch_size}"),
                ("Estado final", outcome.state),
                ("Inseridos", outcome.inserted),
                ("Atualizados", outcome.updated),
                ("Ignorados", outcome.ignored),
                ("Rejeitados", outcome.rejected),
                ("Confirmados no banco", outcome.confirmed),
                ("Registros no destino", outcome.destination_count),
                ("Duração (s)", f"{outcome.duration:.2f}"),
                ("Erro", outcome.error or None),
            ],
        )
    return sheets


def _step_rows(dataset: Dataset, result: PipelineResult) -> Iterable[tuple]:
    reports = {r.step.uid: r for r in result.reports}
    for number, step in enumerate(dataset.pipeline.steps, start=1):
        report = reports.get(step.uid)
        yield (
            number,
            step.title,
            "Aplicada" if report else "Desativada",
            len(report.issues) if report else 0,
            report.note if report else "",
        )


def comparison_tables(comparison: Comparison, policy: str = "full") -> dict[str, pd.DataFrame]:
    summary = [
        ("Registros em A", comparison.rows_a),
        ("Registros em B", comparison.rows_b),
        *comparison.counts.items(),
    ]
    differences = comparison.differences
    return {
        "Resumo": _table(["Item", "Valor"], summary),
        "Diferenças": _table(
            ["Chave", "Registro A", "Registro B", "Campo A", "Campo B", "Anterior", "Atual"],
            (
                (
                    _apply_policy(key, policy),
                    a,
                    b,
                    column_a,
                    column_b,
                    _apply_policy(before, policy),
                    _apply_policy(after, policy),
                )
                for key, a, b, column_a, column_b, before, after in differences.itertuples(
                    index=False, name=None
                )
            ),
        ),
        "Registros": _table(
            ["Chave", "Situação", "Registro A", "Registro B", "Observação"],
            (
                (_apply_policy(key, policy), status, a, b, reason)
                for key, status, a, b, reason in comparison.records.itertuples(
                    index=False, name=None
                )
            ),
        ),
    }


def export_report(
    sheets: dict[str, pd.DataFrame],
    path: Path,
    main_sheet: str,
    protected: Iterable[Path] = (),
    context: TaskContext | None = None,
) -> ExportResult:
    """XLSX e JSON levam todas as tabelas; CSV comporta uma só, ``main_sheet``."""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        result = export_csv(sheets[main_sheet], path, ExportOptions(), protected, context)
        result.notes.append(f"O CSV contém só a tabela “{main_sheet}”.")
        return result
    if suffix == ".xlsx":
        return export_xlsx(sheets, path, ExportOptions(), protected, context)
    if suffix != ".json":
        raise FileError(f"Formato não suportado: {suffix or 'sem extensão'}")

    def plain(value: Any) -> Any:
        return value if value is None or isinstance(value, (str, int)) else format_value(value)

    content = {
        name: [
            {key: plain(value) for key, value in zip(table.columns, row, strict=True)}
            for row in table.itertuples(index=False, name=None)
        ]
        for name, table in sheets.items()
    }
    text = json.dumps(content, ensure_ascii=False, indent=2)
    _check_target(path, protected)
    try:
        write_atomic(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))
    except OSError as error:
        raise FileError(describe_os_error(error, path)) from error
    return ExportResult(path, sum(len(table) for table in sheets.values()))
