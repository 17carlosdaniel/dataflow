"""Leitura de JSON e JSON Lines."""

from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from ..core.project import ImportedData
from ..core.tasks import TaskContext
from ..core.values import WARNING, make_issues
from .common import FileError, build_frame, describe_os_error

DEFAULTS: dict[str, Any] = {
    "lines": False,
    "path_to_records": None,
    "flatten": True,
    "explode": None,
    "columns": None,
}


class _RepeatedKeyError(ValueError):
    pass


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        repeated = [k for k, n in Counter(k for k, _ in pairs).items() if n > 1]
        raise _RepeatedKeyError(f"a chave “{repeated[0]}” aparece mais de uma vez no mesmo objeto")
    return result


def _loads(text: str) -> Any:
    # NaN e Infinity não fazem parte do JSON; entram como texto para não sumirem.
    return json.loads(text, parse_float=Decimal, parse_constant=str, object_pairs_hook=_object)


def _load(path: Path, lines: bool, limit: int | None) -> tuple[Any, list[tuple[int, str, str]]]:
    rejected: list[tuple[int, str, str]] = []
    try:
        if not lines:
            text = path.read_text(encoding="utf-8-sig")
            if not text.strip():
                raise FileError("O arquivo está vazio.")
            return _loads(text), rejected
        records = []
        with path.open(encoding="utf-8-sig") as stream:
            for number, line in enumerate(stream, start=1):
                if not line.strip():
                    continue
                try:
                    item = _loads(line)
                except ValueError as error:
                    rejected.append((number, f"JSON inválido: {_explain(error)}", line.rstrip()))
                    continue
                if isinstance(item, dict):
                    records.append((number, item))
                else:
                    rejected.append((number, "A linha não é um objeto", line.rstrip()))
                if limit is not None and len(records) > limit:
                    break
        return records, rejected
    except UnicodeDecodeError as error:
        raise FileError("O JSON não está em UTF-8.") from error
    except OSError as error:
        raise FileError(describe_os_error(error, path)) from error
    except RecursionError as error:
        raise FileError("O JSON tem níveis demais de aninhamento.") from error
    except ValueError as error:
        raise FileError(f"JSON inválido: {_explain(error)}.") from error


def _explain(error: ValueError) -> str:
    if isinstance(error, json.JSONDecodeError):
        return f"erro na linha {error.lineno}, coluna {error.colno}"
    return str(error)


def is_json_lines(path: Path) -> bool:
    """Verdadeiro quando a primeira linha já é um objeto completo e existe outra depois."""
    if path.suffix.lower() in (".jsonl", ".ndjson"):
        return True
    try:
        with path.open(encoding="utf-8-sig") as stream:
            first = stream.readline()
            return (
                first.lstrip().startswith("{")
                and isinstance(_loads(first), dict)
                and bool(stream.readline().strip())
            )
    except (ValueError, OSError):
        return False


def find_record_paths(path: Path) -> list[tuple[str, int]]:
    """Caminhos do documento que contêm listas de objetos, com a quantidade de cada um."""
    document, _ = _load(path, False, None)
    found: list[tuple[str, int]] = []

    def visit(node: Any, location: str) -> None:
        if isinstance(node, list):
            if node and all(isinstance(item, dict) for item in node):
                found.append((location, len(node)))
        elif isinstance(node, dict):
            for key, value in node.items():
                visit(value, f"{location}/{key}" if location else key)

    visit(document, "")
    if isinstance(document, dict) and not found:
        found.append(("", 1))
    return found


def _select(document: Any, location: str | None) -> Any:
    node = document
    for part in (location or "").split("/"):
        if part:
            if not isinstance(node, dict) or part not in node:
                raise FileError(f"O caminho “{location}” não existe no arquivo.")
            node = node[part]
    return node


def _to_cell(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


def _flatten(record: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key, value in record.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            for inner, item in _flatten(value, f"{name}.").items():
                if inner in output:
                    raise FileError(
                        f"O campo “{inner}” existe solto e aninhado no mesmo registro. "
                        "Importe sem expandir os objetos."
                    )
                output[inner] = item
        elif name in output:
            raise FileError(
                f"O campo “{name}” existe solto e aninhado no mesmo registro. "
                "Importe sem expandir os objetos."
            )
        else:
            output[name] = value
    return output


def read_json(
    source: dict[str, Any], limit: int | None = None, context: TaskContext | None = None
) -> ImportedData:
    path = Path(source["path"])
    options = DEFAULTS | {k: v for k, v in source.items() if k in DEFAULTS}
    context = context or TaskContext()
    document, rejected = _load(path, options["lines"], limit)
    context.check()
    notes: list[str] = []
    if options["lines"]:
        numbered = document
    else:
        node = _select(document, options["path_to_records"])
        if isinstance(node, dict):
            node = [node]
        if not isinstance(node, list):
            raise FileError("O caminho escolhido não contém uma lista de registros.")
        numbered = []
        for number, item in enumerate(node, start=1):
            if isinstance(item, dict):
                numbered.append((number, item))
            else:
                rejected.append((number, "O item não é um objeto", _dump(item)))
        if options["path_to_records"] and isinstance(document, dict):
            top = options["path_to_records"].split("/")[0]
            outside = [key for key in document if key != top]
            if outside:
                notes.append(
                    "Campos fora da lista escolhida não foram importados: "
                    + ", ".join(outside[:8])
                    + ("…" if len(outside) > 8 else "")
                )
    if not numbered:
        raise FileError("Nenhum registro encontrado no JSON.")
    truncated = limit is not None and len(numbered) > limit
    if truncated:
        numbered = numbered[:limit]

    records = [(n, _flatten(item) if options["flatten"] else item) for n, item in numbered]
    explode = options["explode"]
    if explode:
        records, note = _explode(records, explode)
        notes.append(note)

    names: dict[str, None] = {}
    for _, record in records:
        names.update(dict.fromkeys(record))
    if not names:
        raise FileError("Os registros não têm campos.")
    ordered = list(names)
    absent: Counter = Counter()
    lists: set[str] = set()
    rows = []
    for _, record in records:
        row = []
        for name in ordered:
            if name in record:
                value = record[name]
                if isinstance(value, (list, dict)):
                    lists.add(name)
                row.append(_to_cell(value))
            else:
                absent[name] += 1
                row.append(None)
        rows.append(row)
    notes += [
        f"O campo “{name}” não existe em {count} registros (ficou nulo)."
        for name, count in absent.items()
    ]
    if lists:
        notes.append("Listas e estruturas preservadas como texto JSON: " + ", ".join(sorted(lists)))

    numbers = [n for n, _ in records]
    df = build_frame(ordered, rows, numbers, options["columns"])
    issues = []
    if explode:
        # Um item da origem pode gerar várias linhas; a numeração passa a ser sequencial.
        df.index = pd.RangeIndex(1, len(df) + 1)
    if rejected:
        notes.append(f"{len(rejected)} itens rejeitados.")
    for name in ordered:
        if name in df.columns and any(
            v in ("NaN", "Infinity", "-Infinity") for v in df[name] if isinstance(v, str)
        ):
            issues += [
                (row, name, "Número inválido", WARNING, "Constante fora do padrão JSON", v, "")
                for row, v in df[name].items()
                if v in ("NaN", "Infinity", "-Infinity")
            ]
    return ImportedData(
        path.stem,
        df,
        dict(source),
        issues=make_issues(issues),
        rejected=rejected,
        notes=notes,
        truncated=truncated,
    )


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _explode(
    records: list[tuple[int, dict[str, Any]]], name: str
) -> tuple[list[tuple[int, dict[str, Any]]], str]:
    if not any(isinstance(r.get(name), list) for _, r in records):
        raise FileError(f"O campo “{name}” não contém listas.")
    output = []
    for number, record in records:
        items = record.get(name)
        if not isinstance(items, list) or not items:
            output.append((number, record))
            continue
        for item in items:
            base = {k: v for k, v in record.items() if k != name}
            if isinstance(item, dict):
                base |= {f"{name}.{k}": v for k, v in _flatten(item).items()}
            else:
                base[name] = item
            output.append((number, base))
    return output, (
        f"A lista “{name}” foi expandida: {len(records)} registros viraram {len(output)} linhas."
    )
