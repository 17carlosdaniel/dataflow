"""Identificação de tipos e diagnóstico de qualidade."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import pandas as pd

from . import brazil, dates, numbers
from .duplicates import DuplicateReport, find_duplicates
from .operations import VALUE_RULES
from .tasks import TaskContext
from .values import (
    INFO,
    WARNING,
    blank_kind,
    convert_values,
    format_value,
    is_blank,
    join_issues,
    make_issues,
)

TYPE_LABELS = {
    "empty": "Vazio",
    "text": "Texto",
    "integer": "Inteiro",
    "decimal": "Decimal",
    "boolean": "Lógico",
    "date": "Data",
    "datetime": "Data e hora",
    "mixed": "Misto",
    "identifier": "Identificador",
    "cpf": "CPF",
    "cnpj": "CNPJ",
    "cep": "CEP",
    "phone": "Telefone",
    "email": "E-mail",
    "state": "UF",
    "number": "Número",
}
# Tipos que o usuário pode atribuir a uma coluna para orientar o diagnóstico.
ASSIGNABLE = [
    "text",
    "identifier",
    "number",
    "date",
    "cpf",
    "cnpj",
    "cep",
    "phone",
    "email",
    "state",
]

_SAMPLE = 2000
_THRESHOLD = 0.8
_HINTED_THRESHOLD = 0.4
_HINTS = {
    "cpf": r"cpf",
    "cnpj": r"cnpj",
    "cep": r"cep",
    "phone": r"telefones?|fones?|celular(es)?|tel|whatsapp",
    "email": r"e_?mails?",
    "state": r"uf|estado",
    "identifier": r"cod(igo)?|id|matricula|documento|rg|sku|chave|num(ero)?_\w+",
}


def _is_masked(pattern: str) -> Callable[[str], bool]:
    return lambda text: bool(re.fullmatch(pattern, text))


_SHAPES: dict[str, Callable[[str], bool]] = {
    "email": lambda t: "@" in t,
    "cpf": lambda t: (
        bool(re.fullmatch(r"\d{3}\.\d{3}\.\d{3}-\d{2}", t))
        or (len(t) == 11 and t.isdigit() and not brazil.check_cpf(t).problem)
    ),
    "cnpj": lambda t: (
        bool(re.fullmatch(r"\w{2}\.\w{3}\.\w{3}/\w{4}-\d{2}", t))
        or (len(t) == 14 and not brazil.check_cnpj(t).problem)
    ),
    "cep": _is_masked(r"\d{5}-\d{3}"),
    "phone": _is_masked(r"(\+55\s?)?\(\d{2}\)\s?\d{4,5}[-\s]?\d{4}|\+55[\d\s-]{10,14}"),
    "state": lambda t: t.upper() in brazil.STATES,
    "date": dates.looks_like_date,
    "boolean": lambda t: (
        t.casefold() in {"sim", "não", "nao", "true", "false", "verdadeiro", "falso", "s", "n"}
    ),
    "identifier": lambda t: bool(re.fullmatch(r"0\d+|\d+(?:[-./]\d+)+", t)),
    "integer": lambda t: bool(re.fullmatch(r"-?(0|[1-9]\d{0,17})", t)),
    "number": lambda t: (
        any(c.isdigit() for c in t)
        and numbers.parse_number(t).category in ("", numbers.AMBIGUOUS, "Moeda divergente")
    ),
}
# Com o nome da coluna a favor, basta um formato aproximado; o que não validar vira inconsistência.
_HINTED_SHAPES: dict[str, Callable[[str], bool]] = {
    "cpf": _is_masked(r"[\d.\-/ ]{8,16}"),
    "cnpj": _is_masked(r"[\dA-Za-z.\-/ ]{11,20}"),
    "cep": _is_masked(r"[\d.\- ]{7,10}"),
    "phone": _is_masked(r"[\d()+.\- ]{8,22}(\s*(ramal|r\.)\s*\d+)?"),
    "email": lambda t: "@" in t or "." in t,
    "state": lambda t: not brazil.convert_state(t).problem,
    "identifier": _is_masked(r"[\w./\-]{1,40}"),
}


def storage_type(values: Iterable[Any]) -> str:
    """Tipo com que os valores estão guardados agora, ignorando vazios."""
    names = {
        str: "text",
        int: "integer",
        Decimal: "decimal",
        float: "decimal",
        bool: "boolean",
        dt.date: "date",
        dt.datetime: "datetime",
    }
    values = list(values)
    found = set(map(type, values))
    kinds = {
        names.get(kind, "text")
        for kind in found
        if any(type(value) is kind and not is_blank(value) for value in values)
    }
    if not kinds:
        return "text" if str in found else "empty"
    if kinds <= {"integer", "decimal"}:
        return "decimal" if "decimal" in kinds else "integer"
    if kinds == {"date", "datetime"}:
        return "datetime"
    return kinds.pop() if len(kinds) == 1 else "mixed"


def _name_hint(name: str) -> str | None:
    normalized = re.sub(r"[^a-z0-9]+", "_", brazil.strip_accents(str(name)).lower()).strip("_")
    parts = {normalized, *normalized.split("_")}
    for kind, pattern in _HINTS.items():
        if any(re.fullmatch(pattern, part) for part in parts):
            return kind
    return None


def recommend_type(name: str, counts: Counter) -> str:
    """Sugere um tipo pelo conteúdo, com até 2.000 valores distintos, e pelo nome da coluna.

    É só uma recomendação: nada é convertido por causa dela.
    """
    filled = [(v, n) for v, n in counts.items() if not is_blank(v)]
    if not filled:
        return "empty"
    kind = storage_type(v for v, _ in filled)
    if kind not in ("text", "mixed"):
        return kind
    sample = [(v.strip(), n) for v, n in filled if isinstance(v, str)][:_SAMPLE]
    total = sum(n for _, n in sample)

    def share(shape: Callable[[str], bool]) -> float:
        return sum(n for text, n in sample if shape(text)) / total

    hint = _name_hint(name)
    if hint and share(_HINTED_SHAPES[hint]) >= _HINTED_THRESHOLD:
        return hint
    shares = {kind: share(shape) for kind, shape in _SHAPES.items()}
    # Um único código com zero à esquerda basta para a coluna numérica ser identificador.
    if shares["identifier"]:
        shares["identifier"] += shares["integer"]
    for candidate in (
        "email",
        "cpf",
        "cnpj",
        "cep",
        "phone",
        "state",
        "date",
        "boolean",
        "identifier",
        "integer",
        "number",
    ):
        if shares[candidate] >= _THRESHOLD:
            return candidate
    return "text"


@dataclass
class ColumnProfile:
    name: str
    stored: str
    recommended: str
    assigned: bool
    blank: int
    total: int
    distinct: int
    minimum: str
    maximum: str
    min_length: int
    max_length: int
    invalid: int
    warnings: int
    constant: bool
    blank_kinds: dict[str, int]
    examples: list[str] = field(default_factory=list)
    hint: str = ""

    @property
    def filled_percent(self) -> float:
        return 100 * (self.total - self.blank) / self.total if self.total else 0.0


@dataclass
class QualityReport:
    rows: int
    columns: list[ColumnProfile]
    duplicates: DuplicateReport
    issues: pd.DataFrame
    blank_cells: int
    invalid_cells: int
    warning_cells: int

    @property
    def empty_columns(self) -> list[str]:
        return [c.name for c in self.columns if c.blank == c.total]

    @property
    def constant_columns(self) -> list[str]:
        return [c.name for c in self.columns if c.constant]

    @property
    def mixed_columns(self) -> list[str]:
        return [c.name for c in self.columns if c.stored == "mixed"]


_RULE_FOR_TYPE = {
    "cpf": "cpf",
    "cnpj": "cnpj",
    "cep": "cep",
    "phone": "phone",
    "email": "email",
    "state": "state",
    "date": "date",
    "datetime": "date",
    "number": "number",
    "integer": "number",
    "decimal": "number",
}


def _range(counts: Counter, kind: str) -> tuple[str, str]:
    """Menor e maior valor na ordem do tipo recomendado; ambíguos e inválidos ficam de fora."""
    filled = [v for v in counts if not is_blank(v)]
    if kind in ("integer", "decimal", "number"):
        parsed = [numbers.parse_number(v) for v in filled]
    elif kind in ("date", "datetime"):
        parsed = [dates.parse_date(v) for v in filled]
    else:
        texts = [format_value(v) for v in filled]
        return (min(texts), max(texts)) if texts else ("", "")
    valid = [p.value for p in parsed if not p.problem]
    if not valid:
        return "", ""

    def order(value: Any) -> Any:
        if isinstance(value, dt.datetime):
            return value.isoformat()
        return value.isoformat() if isinstance(value, dt.date) else value

    return format_value(min(valid, key=order)), format_value(max(valid, key=order))


def _date_hint(counts: Counter) -> str:
    day_first = month_first = 0
    for value, count in counts.items():
        match = re.match(r"\s*(\d{1,2})[/.\-](\d{1,2})[/.\-]\d{4}", str(value))
        if match:
            first, second = int(match.group(1)), int(match.group(2))
            day_first += count * (12 < first <= 31 and second <= 12)
            month_first += count * (first <= 12 < second <= 31)
    if day_first and not month_first:
        return f"{day_first} valores só cabem em dia/mês; nenhum só em mês/dia"
    if month_first and not day_first:
        return f"{month_first} valores só cabem em mês/dia; nenhum só em dia/mês"
    if day_first:
        return f"Formatos misturados: {day_first} em dia/mês e {month_first} em mês/dia"
    return ""


def profile_column(
    series: pd.Series, assigned: str | None = None, markers: Iterable[str] = ()
) -> tuple[ColumnProfile, pd.DataFrame]:
    rows, values = series.index.tolist(), series.tolist()
    stored = storage_type(values)
    # Counter trataria 1, True e Decimal(1) como iguais; separar só quando há mistura de tipos.
    if stored in ("mixed", "decimal"):
        distinct = {(type(v), str(v)): v for v in values}
        frequency = Counter((type(v), str(v)) for v in values)
        pairs = [(distinct[key], n) for key, n in frequency.items()]
        counts = Counter(dict(pairs)) if stored == "decimal" else None
    else:
        counts = Counter(values)
        pairs = list(counts.items())
    if counts is None:
        counts = Counter({format_value(v): n for v, n in pairs if not is_blank(v)})

    kinds: Counter = Counter()
    distinct_filled = 0
    min_length, max_length = None, 0
    for value, count in pairs:
        kind = blank_kind(value, markers)
        if kind:
            kinds[kind] += count
        else:
            distinct_filled += 1
            length = len(format_value(value))
            min_length = length if min_length is None else min(min_length, length)
            max_length = max(max_length, length)

    recommended = assigned or recommend_type(series.name, counts)
    problems: list[tuple] = []
    rule = _RULE_FOR_TYPE.get(recommended)
    if rule:
        problems = convert_values(series, VALUE_RULES[rule])[1]
    spaces = [
        (
            row,
            series.name,
            "Espaços extras",
            INFO,
            "Espaços nas pontas ou duplicados",
            value,
            "Remover espaços",
        )
        for row, value in zip(rows, values, strict=True)
        if type(value) is str and (value != value.strip() or "  " in value) and not is_blank(value)
    ]
    blanks = (
        [
            (row, series.name, "Campo vazio", INFO, f"Campo vazio: {kind}", value, "")
            for row, value in zip(rows, values, strict=True)
            if (kind := blank_kind(value, markers))
        ]
        if kinds
        else []
    )
    blank = sum(kinds.values())
    minimum, maximum = _range(counts, recommended)
    invalid = sum(1 for p in problems if p[3] == "erro")
    profile = ColumnProfile(
        name=series.name,
        stored=stored,
        recommended=recommended,
        assigned=assigned is not None,
        blank=blank,
        total=len(values),
        distinct=distinct_filled,
        minimum=minimum,
        maximum=maximum,
        min_length=min_length or 0,
        max_length=max_length,
        invalid=invalid,
        warnings=sum(1 for p in problems if p[3] == WARNING),
        constant=distinct_filled == 1 and blank == 0 and len(values) > 1,
        blank_kinds=dict(kinds),
        examples=list(dict.fromkeys(format_value(p[5]) for p in problems))[:5],
        hint=_date_hint(counts) if recommended in ("date", "datetime") else "",
    )
    return profile, make_issues(problems + spaces + blanks)


def analyze(
    df: pd.DataFrame,
    assigned: dict[str, str] | None = None,
    markers: Iterable[str] = (),
    context: TaskContext | None = None,
) -> QualityReport:
    """Diagnóstico sobre todos os registros. Só a sugestão de tipo usa amostra."""
    context = context or TaskContext()
    markers = set(markers)
    profiles, parts = [], []
    total = len(df.columns) + 1
    for position, name in enumerate(df.columns):
        context.progress(position, total, f"Analisando {name}")
        profile, issues = profile_column(df[name], (assigned or {}).get(name), markers)
        profiles.append(profile)
        parts.append(issues)
    context.progress(total - 1, total, "Procurando linhas duplicadas")
    duplicated = find_duplicates(df)
    parts.append(
        make_issues(
            [
                (
                    row,
                    "",
                    "Linha duplicada",
                    WARNING,
                    f"Linha idêntica no grupo {group}",
                    None,
                    "Revise em Duplicados",
                )
                for row, group in duplicated.groups.items()
            ]
        )
    )
    return QualityReport(
        rows=len(df),
        columns=profiles,
        duplicates=duplicated,
        issues=join_issues(parts),
        blank_cells=sum(p.blank for p in profiles),
        invalid_cells=sum(p.invalid for p in profiles),
        warning_cells=sum(p.warnings for p in profiles),
    )
