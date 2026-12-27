"""Catálogo de operações de tratamento.

Cada operação é uma função pura ``(DataFrame, parâmetros) -> OpResult``. A descrição dos
parâmetros serve ao mesmo tempo para validar receitas e para montar o formulário da
interface, de modo que não existem duas definições da mesma regra.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from statistics import median
from typing import Any

import pandas as pd

from . import brazil, dates, duplicates, numbers
from .values import (
    ERROR,
    INFO,
    WARNING,
    Outcome,
    amount,
    blank_kind,
    blank_mask,
    comparable,
    convert_values,
    empty_issues,
    format_value,
    is_blank,
    make_issues,
    object_series,
)


class OperationError(Exception):
    """Parâmetros ou dados não permitem executar a operação."""


@dataclass
class OpResult:
    df: pd.DataFrame
    issues: pd.DataFrame = field(default_factory=empty_issues)
    note: str = ""


@dataclass(frozen=True)
class Param:
    name: str
    label: str
    kind: str  # column, columns, new_column, choice, text, bool, int, rows, value
    default: Any = None
    choices: dict[str, str] | None = None
    help: str = ""
    optional: bool = False
    show_if: tuple[str, tuple[Any, ...]] | None = None


@dataclass(frozen=True)
class Operation:
    key: str
    label: str
    category: str
    params: tuple[Param, ...]
    run: Callable[[pd.DataFrame, dict[str, Any]], OpResult]
    describe: Callable[[dict[str, Any]], str]
    schema: Callable[[list[str], dict[str, Any]], list[str]] = lambda columns, params: columns
    # Operações presas a registros específicos carregam dados e não servem para receitas.
    portable: bool = True


OPERATIONS: dict[str, Operation] = {}


def _register(
    key: str,
    label: str,
    category: str,
    params: list[Param],
    describe: Callable[[dict[str, Any]], str],
    schema: Callable[[list[str], dict[str, Any]], list[str]] | None = None,
    portable: bool = True,
) -> Callable:
    def decorator(run: Callable[[pd.DataFrame, dict[str, Any]], OpResult]) -> Callable:
        extra = {"schema": schema} if schema else {}
        OPERATIONS[key] = Operation(
            key, label, category, tuple(params), run, describe, portable=portable, **extra
        )
        return run

    return decorator


COLUMN = Param("column", "Coluna", "column")
COLUMNS = Param("columns", "Colunas", "columns")


def _names(params: dict[str, Any], key: str = "columns") -> str:
    names = params.get(key) or []
    names = [names] if isinstance(names, str) else names
    if len(names) > 3:
        return f"{', '.join(names[:3])} e mais {len(names) - 3}"
    return ", ".join(names)


def _on_columns(title: str) -> Callable[[dict[str, Any]], str]:
    return lambda params: f"{title}: {_names(params)}"


def _add_columns(*keys: str) -> Callable[[list[str], dict[str, Any]], list[str]]:
    def schema(columns: list[str], params: dict[str, Any]) -> list[str]:
        for key in keys:
            name = (params.get(key) or "").strip()
            if not name:
                raise OperationError("Informe o nome da nova coluna.")
            if name in columns:
                raise OperationError(f"Já existe uma coluna chamada “{name}”.")
            columns = [*columns, name]
        return columns

    return schema


def _convert(
    df: pd.DataFrame, columns: list[str], convert: Callable[[Any], Outcome], skip_blank: bool = True
) -> OpResult:
    result = df.copy(deep=False)
    problems: list[tuple] = []
    for name in columns:
        result[name], found = convert_values(df[name], convert, skip_blank)
        problems += found
    return OpResult(result, make_issues(problems))


def _text_only(change: Callable[[str], str]) -> Callable[[Any], Outcome]:
    return lambda value: Outcome(change(value) if isinstance(value, str) else value)


# --- Textos ---------------------------------------------------------------------------------

TEXT = "Textos"


@_register(
    "trim",
    "Remover espaços nas pontas",
    TEXT,
    [
        COLUMNS,
        Param(
            "side",
            "Posição",
            "choice",
            "both",
            {"both": "Início e fim", "start": "Início", "end": "Fim"},
        ),
    ],
    _on_columns("Remover espaços nas pontas"),
)
def _trim(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    strip = {"both": str.strip, "start": str.lstrip, "end": str.rstrip}[p["side"]]
    return _convert(df, p["columns"], _text_only(strip), skip_blank=False)


@_register(
    "collapse_spaces",
    "Remover espaços duplicados",
    TEXT,
    [COLUMNS],
    _on_columns("Remover espaços duplicados"),
)
def _collapse(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    pattern = re.compile(r"[ \t\u00a0]{2,}")
    return _convert(df, p["columns"], _text_only(lambda t: pattern.sub(" ", t)))


_PARTICLES = {"da", "de", "do", "das", "dos", "e", "di", "du", "del", "von", "van"}
_WORD = re.compile(r"[^\W\d_]+")


def _title_case(text: str, keep: set[str]) -> str:
    words = text.split(" ")
    output = []
    for position, word in enumerate(words):
        upper = word.upper()
        if upper in keep:
            output.append(upper)
        elif position and word.lower() in _PARTICLES:
            output.append(word.lower())
        elif any(c.isdigit() for c in word):
            output.append(word)
        else:
            output.append(_WORD.sub(lambda m: m.group()[0].upper() + m.group()[1:].lower(), word))
    return " ".join(output)


@_register(
    "change_case",
    "Maiúsculas, minúsculas e capitalização",
    TEXT,
    [
        COLUMNS,
        Param(
            "mode",
            "Converter para",
            "choice",
            "title",
            {"title": "Capitalização de nomes", "upper": "MAIÚSCULAS", "lower": "minúsculas"},
        ),
        Param(
            "keep",
            "Siglas preservadas",
            "text",
            "S/A, S.A., EPP, ME, MEI, LTDA",
            help="Separadas por vírgula. Ficam sempre em maiúsculas.",
            optional=True,
            show_if=("mode", ("title",)),
        ),
    ],
    lambda p: (
        {"title": "Capitalizar", "upper": "Maiúsculas", "lower": "Minúsculas"}[p["mode"]]
        + f": {_names(p)}"
    ),
)
def _change_case(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    if p["mode"] == "title":
        keep = {word.strip().upper() for word in (p["keep"] or "").split(",") if word.strip()}
        return _convert(df, p["columns"], _text_only(lambda t: _title_case(t, keep)))
    return _convert(df, p["columns"], _text_only(getattr(str, p["mode"])))


@_register(
    "remove_characters",
    "Remover caracteres",
    TEXT,
    [
        COLUMNS,
        Param(
            "characters",
            "Caracteres a remover",
            "text",
            "",
            help="Cada caractere digitado é removido, inclusive espaço.",
        ),
    ],
    lambda p: f"Remover “{p['characters']}”: {_names(p)}",
)
def _remove_characters(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    table = dict.fromkeys(map(ord, p["characters"]))
    return _convert(df, p["columns"], _text_only(lambda t: t.translate(table)))


@_register(
    "replace_value",
    "Substituir valores",
    TEXT,
    [
        COLUMNS,
        Param("find", "Localizar", "text", ""),
        Param("replacement", "Substituir por", "text", "", optional=True),
        Param("whole", "Somente quando for a célula inteira", "bool", False),
        Param("match_case", "Diferenciar maiúsculas", "bool", True),
    ],
    lambda p: f"Substituir “{p['find']}” por “{p['replacement']}”: {_names(p)}",
)
def _replace(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    find, replacement = p["find"], p["replacement"] or ""
    flags = 0 if p["match_case"] else re.IGNORECASE
    pattern = re.compile(re.escape(find), flags)

    def change(text: str) -> str:
        if p["whole"]:
            return replacement if pattern.fullmatch(text) else text
        return pattern.sub(lambda _: replacement, text)

    return _convert(df, p["columns"], _text_only(change), skip_blank=False)


@_register(
    "remove_line_breaks",
    "Remover quebras de linha",
    TEXT,
    [COLUMNS],
    _on_columns("Remover quebras de linha"),
)
def _line_breaks(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    pattern = re.compile(r"[ \t]*[\r\n\u2028\u2029]+[ \t]*")
    return _convert(df, p["columns"], _text_only(lambda t: pattern.sub(" ", t)))


@_register(
    "normalize_unicode",
    "Normalizar caracteres Unicode",
    TEXT,
    [
        COLUMNS,
        Param(
            "form",
            "Forma",
            "choice",
            "NFC",
            {"NFC": "Unificar acentos (NFC)", "NFKC": "Unificar também símbolos (NFKC)"},
        ),
        Param(
            "remove_accents",
            "Remover acentos",
            "bool",
            False,
            help="Perde informação do nome original. Desligado por padrão.",
        ),
    ],
    lambda p: ("Remover acentos: " if p["remove_accents"] else "Normalizar Unicode: ") + _names(p),
)
def _unicode(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    def change(text: str) -> str:
        text = unicodedata.normalize(p["form"], text)
        return brazil.strip_accents(text) if p["remove_accents"] else text

    return _convert(df, p["columns"], _text_only(change))


# --- Colunas --------------------------------------------------------------------------------

STRUCTURE = "Colunas"


def _split_names(p: dict[str, Any]) -> list[str]:
    return [name.strip() for name in p["new_columns"].split(",") if name.strip()]


def _split_schema(columns: list[str], p: dict[str, Any]) -> list[str]:
    names = _split_names(p)
    if len(names) < 2:
        raise OperationError("Informe ao menos dois nomes de coluna, separados por vírgula.")
    repeated = [name for name in names if name in columns or names.count(name) > 1]
    if repeated:
        raise OperationError(f"Nome de coluna repetido: “{repeated[0]}”.")
    return [*columns, *names]


@_register(
    "split_column",
    "Separar coluna",
    STRUCTURE,
    [
        COLUMN,
        Param("separator", "Separador", "text", " "),
        Param(
            "new_columns",
            "Novas colunas",
            "text",
            "",
            help="Nomes separados por vírgula. A última recebe todo o restante do texto.",
        ),
    ],
    lambda p: f"Separar {p['column']} em {p['new_columns']}",
    _split_schema,
)
def _split(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    names = _split_names(p)
    pieces: list[list[Any]] = [[] for _ in names]
    problems = []
    source = df[p["column"]]
    for row, value in zip(source.index.tolist(), source.tolist(), strict=True):
        if is_blank(value):
            parts = []
        else:
            parts = format_value(value).split(p["separator"], len(names) - 1)
            if len(parts) < len(names):
                problems.append(
                    (
                        row,
                        p["column"],
                        "Separação incompleta",
                        INFO,
                        f"Gerou {len(parts)} de {len(names)} partes",
                        value,
                        "",
                    )
                )
        for i, target in enumerate(pieces):
            target.append(parts[i] if i < len(parts) else None)
    result = df.copy(deep=False)
    for name, values in zip(names, pieces, strict=True):
        result[name] = object_series(values, df.index, name)
    return OpResult(result, make_issues(problems))


@_register(
    "concat_columns",
    "Concatenar colunas",
    STRUCTURE,
    [
        COLUMNS,
        Param("separator", "Separador", "text", " ", optional=True),
        Param("new_column", "Nova coluna", "new_column", ""),
    ],
    lambda p: f"Concatenar {_names(p)} em {p['new_column']}",
    _add_columns("new_column"),
)
def _concat(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    separator = p["separator"] or ""
    values = []
    for cells in zip(*(df[name].tolist() for name in p["columns"]), strict=True):
        parts = [format_value(cell) for cell in cells if not is_blank(cell)]
        values.append(separator.join(parts) if parts else None)
    result = df.copy(deep=False)
    result[p["new_column"].strip()] = object_series(values, df.index)
    return OpResult(result)


def _rename_schema(columns: list[str], p: dict[str, Any]) -> list[str]:
    added = _add_columns("new_name")([c for c in columns if c != p["column"]], p)
    return [added[-1] if c == p["column"] else c for c in columns]


@_register(
    "rename_column",
    "Renomear coluna",
    STRUCTURE,
    [COLUMN, Param("new_name", "Novo nome", "new_column", "")],
    lambda p: f"Renomear {p['column']} para {p['new_name']}",
    _rename_schema,
)
def _rename(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    return OpResult(
        df.rename(columns={p["column"]: p["new_name"].strip()}),
        note=f"Coluna renomeada: {p['column']} → {p['new_name'].strip()}",
    )


def _drop_schema(columns: list[str], p: dict[str, Any]) -> list[str]:
    left = [c for c in columns if c not in p["columns"]]
    if not left:
        raise OperationError("Ao menos uma coluna precisa permanecer.")
    return left


@_register(
    "drop_columns",
    "Remover colunas",
    STRUCTURE,
    [COLUMNS],
    _on_columns("Remover colunas"),
    _drop_schema,
)
def _drop(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    return OpResult(df.drop(columns=p["columns"]), note=f"Colunas removidas: {_names(p)}")


# --- Tipos ----------------------------------------------------------------------------------

TYPES = "Tipos"


@_register(
    "convert_dates",
    "Padronizar datas",
    TYPES,
    [
        COLUMNS,
        Param(
            "order",
            "Formato de entrada",
            "choice",
            "auto",
            dates.ORDERS,
            help="Datas no padrão AAAA-MM-DD são sempre reconhecidas.",
        ),
        Param("output", "Resultado", "choice", "typed", dates.OUTPUTS),
        Param("excel_serial", "Aceitar números de série do Excel", "bool", False),
        Param(
            "drop_time",
            "Autorizar descarte do horário",
            "bool",
            False,
            show_if=("output", ("date",)),
        ),
    ],
    _on_columns("Padronizar datas"),
)
def _dates(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    return _convert(
        df,
        p["columns"],
        lambda v: dates.convert_date(v, p["order"], p["output"], p["excel_serial"], p["drop_time"]),
    )


@_register(
    "convert_numbers",
    "Converter números e valores",
    TYPES,
    [
        COLUMNS,
        Param("style", "Formato de entrada", "choice", "auto", numbers.FORMATS),
        Param(
            "target",
            "Resultado",
            "choice",
            "decimal",
            {"decimal": "Decimal exato", "integer": "Inteiro"},
        ),
        Param("currency", "Moeda esperada", "text", "R$", optional=True),
        Param(
            "places",
            "Casas decimais",
            "int",
            None,
            optional=True,
            help="Vazio mantém as casas do valor original.",
            show_if=("target", ("decimal",)),
        ),
        Param("rounding", "Arredondamento", "choice", "none", numbers.ROUNDINGS),
    ],
    _on_columns("Converter números"),
)
def _numbers(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    def convert(value: Any) -> Outcome:
        if isinstance(value, str) and p["target"] == "integer" and re.match(r"0\d", value.strip()):
            return Outcome(
                value,
                "Zeros à esquerda seriam perdidos",
                "Perda de informação",
                WARNING,
                "Mantenha identificadores como texto",
            )
        return numbers.convert_number(
            value,
            p["style"],
            p["currency"] or "",
            p["places"],
            p["rounding"],
            p["target"] == "integer",
        )

    return _convert(df, p["columns"], convert)


@_register(
    "convert_boolean",
    "Converter para verdadeiro/falso",
    TYPES,
    [
        COLUMNS,
        Param("true_values", "Valores verdadeiros", "text", "sim, s, verdadeiro, true, 1, ativo"),
        Param("false_values", "Valores falsos", "text", "não, nao, n, falso, false, 0, inativo"),
    ],
    _on_columns("Converter para verdadeiro/falso"),
)
def _boolean(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    lookup = {}
    for key, flag in (("true_values", True), ("false_values", False)):
        for item in p[key].split(","):
            text = item.strip().casefold()
            if lookup.get(text, flag) != flag:
                raise OperationError(f"“{item.strip()}” está nas duas listas.")
            lookup[text] = flag

    def convert(value: Any) -> Outcome:
        flag = lookup.get(comparable(value).strip().casefold())
        if flag is None:
            return Outcome(value, "Valor lógico não reconhecido", "Valor lógico inválido")
        return Outcome(flag)

    return _convert(df, p["columns"], convert)


@_register(
    "convert_text",
    "Converter para texto",
    TYPES,
    [COLUMNS],
    _on_columns("Converter para texto"),
)
def _to_text(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    return _convert(df, p["columns"], lambda v: Outcome(format_value(v)))


# --- Dados brasileiros ----------------------------------------------------------------------

BRAZIL = "Dados brasileiros"


@_register(
    "normalize_phone",
    "Padronizar telefones",
    BRAZIL,
    [
        COLUMNS,
        Param("output", "Formato", "choice", "mask", brazil.PHONE_OUTPUTS),
        Param("country", "País", "choice", "BR", {"BR": "Brasil (+55)"}),
        Param(
            "extension",
            "Ramal",
            "choice",
            "keep",
            {"keep": "Manter no fim do número", "column": "Separar em nova coluna"},
        ),
    ],
    _on_columns("Padronizar telefones"),
    lambda columns, p: _phone_schema(columns, p),
)
def _phones(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    keep = p["extension"] == "keep"
    result = _convert(df, p["columns"], lambda v: brazil.convert_phone(v, p["output"], keep))
    if not keep:
        for name in p["columns"]:
            values, _ = convert_values(
                df[name], lambda v: Outcome(brazil.parse_phone(v).extension or None)
            )
            result.df[f"{name}_ramal"] = values
    return result


def _phone_schema(columns: list[str], p: dict[str, Any]) -> list[str]:
    if p["extension"] == "keep":
        return columns
    for name in p["columns"]:
        columns = _add_columns("name")(columns, {"name": f"{name}_ramal"})
    return columns


@_register(
    "normalize_document",
    "Padronizar CPF, CNPJ e CEP",
    BRAZIL,
    [
        COLUMNS,
        Param("kind", "Documento", "choice", "cpf", {"cpf": "CPF", "cnpj": "CNPJ", "cep": "CEP"}),
        Param("output", "Formato", "choice", "mask", brazil.OUTPUTS),
    ],
    lambda p: f"Padronizar {p['kind'].upper()}: {_names(p)}",
)
def _documents(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    return _convert(df, p["columns"], lambda v: brazil.convert_document(v, p["kind"], p["output"]))


@_register(
    "normalize_email",
    "Padronizar e-mails",
    BRAZIL,
    [
        COLUMNS,
        Param(
            "lowercase",
            "Tudo em minúsculas",
            "bool",
            True,
            help="Desligado, só o domínio é convertido.",
        ),
    ],
    _on_columns("Padronizar e-mails"),
)
def _emails(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    return _convert(df, p["columns"], lambda v: brazil.convert_email(v, p["lowercase"]))


@_register(
    "normalize_state",
    "Padronizar UF",
    BRAZIL,
    [COLUMNS],
    _on_columns("Padronizar UF"),
)
def _states(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    return _convert(df, p["columns"], brazil.convert_state)


# --- Vazios ---------------------------------------------------------------------------------

BLANKS = "Campos vazios"


@_register(
    "blanks_to_null",
    "Converter vazios em nulo",
    BLANKS,
    [
        COLUMNS,
        Param("empty", "Texto vazio e só espaços", "bool", True),
        Param(
            "markers",
            "Marcadores de ausência",
            "text",
            "",
            optional=True,
            help="Separados por vírgula. Ex.: NA, N/A, NULL, -. Nada é presumido.",
        ),
    ],
    lambda p: (
        f"Vazios para nulo: {_names(p)}"
        + (f" (marcadores: {p['markers']})" if p["markers"] else "")
    ),
)
def _blanks_to_null(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    markers = {m.strip() for m in (p["markers"] or "").split(",") if m.strip()}

    def convert(value: Any) -> Outcome:
        kind = blank_kind(value, markers)
        if kind == "marcador" or (kind and p["empty"]) or kind == "NaN":
            return Outcome(None)
        return Outcome(value)

    return _convert(df, p["columns"], convert, skip_blank=False)


FILL_METHODS = {
    "value": "Texto ou valor padrão",
    "previous": "Valor anterior",
    "next": "Valor seguinte",
    "mean": "Média (somente números)",
    "median": "Mediana (somente números)",
}


@_register(
    "fill_blanks",
    "Preencher vazios",
    BLANKS,
    [
        COLUMNS,
        Param("method", "Preencher com", "choice", "value", FILL_METHODS),
        Param("value", "Valor", "text", "", show_if=("method", ("value",))),
    ],
    lambda p: f"Preencher vazios com {FILL_METHODS[p['method']].lower()}: {_names(p)}",
)
def _fill(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    result = df.copy(deep=False)
    problems: list[tuple] = []
    for name in p["columns"]:
        series = df[name]
        mask = blank_mask(series)
        if p["method"] in ("previous", "next"):
            marked = series.where(~mask, None)
            filled = marked.ffill() if p["method"] == "previous" else marked.bfill()
            values = [None if pd.isna(v) else v for v in filled.tolist()]
            problems += [
                (row, name, "Não preenchido", WARNING, "Não há valor para copiar", old, "")
                for row, old, new in zip(
                    series.index.tolist(), series.tolist(), values, strict=True
                )
                if new is None
            ]
        else:
            filler = p["value"] if p["method"] == "value" else _statistic(series[~mask], p)
            values = [
                filler if empty else v
                for v, empty in zip(series.tolist(), mask.tolist(), strict=True)
            ]
        # Quando não há o que copiar, o vazio original permanece como estava.
        values = [
            old if new is None else new for old, new in zip(series.tolist(), values, strict=True)
        ]
        result[name] = object_series(values, df.index, name)
    return OpResult(result, make_issues(problems))


def _statistic(filled: pd.Series, p: dict[str, Any]) -> Decimal:
    values = filled.tolist()
    if not values or any(isinstance(v, bool) or not isinstance(v, (int, Decimal)) for v in values):
        raise OperationError(
            f"Média e mediana exigem coluna numérica. Converta “{filled.name}” para número antes; "
            "documentos, telefones e códigos não devem ser preenchidos assim."
        )
    decimals = [Decimal(v) for v in values]
    places = max(-min(d.as_tuple().exponent, 0) for d in decimals)
    value = sum(decimals) / len(decimals) if p["method"] == "mean" else median(decimals)
    return value.quantize(Decimal(1).scaleb(-places))


@_register(
    "drop_blank_rows",
    "Remover registros com vazios",
    BLANKS,
    [
        COLUMNS,
        Param(
            "condition",
            "Remover quando",
            "choice",
            "all",
            {
                "all": "Todas as colunas escolhidas estiverem vazias",
                "any": "Qualquer coluna escolhida estiver vazia",
            },
        ),
    ],
    _on_columns("Remover registros vazios em"),
)
def _drop_blank(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    masks = pd.DataFrame({name: blank_mask(df[name]) for name in p["columns"]}, index=df.index)
    drop = masks.all(axis=1) if p["condition"] == "all" else masks.any(axis=1)
    return OpResult(
        df[~drop], note=amount(int(drop.sum()), "registro removido", "registros removidos")
    )


@_register(
    "mark_blanks",
    "Marcar vazios para revisão",
    BLANKS,
    [COLUMNS, Param("new_column", "Coluna de marcação", "new_column", "revisar_vazios")],
    lambda p: f"Marcar vazios para revisão: {_names(p)}",
    _add_columns("new_column"),
)
def _mark_blanks(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    masks = [blank_mask(df[name]).tolist() for name in p["columns"]]
    values = []
    for flags in zip(*masks, strict=True):
        names = [name for name, blank in zip(p["columns"], flags, strict=True) if blank]
        values.append("Vazio: " + ", ".join(names) if names else None)
    result = df.copy(deep=False)
    result[p["new_column"].strip()] = object_series(values, df.index)
    return OpResult(result)


# --- Duplicados -----------------------------------------------------------------------------

DUPLICATES = "Duplicados"
_DUP_COLUMNS = Param(
    "columns",
    "Colunas da chave",
    "columns",
    [],
    optional=True,
    help="Sem seleção, compara a linha inteira. Registros com chave vazia não são agrupados.",
)
_DUP_NORMALIZE = Param("normalize", "Comparação", "choice", "exact", duplicates.NORMALIZATIONS)


def _duplicate_note(report: duplicates.DuplicateReport) -> str:
    note = ", ".join(
        [
            amount(report.group_count, "grupo", "grupos"),
            amount(report.record_count, "registro envolvido", "registros envolvidos"),
            amount(report.surplus_count, "excedente", "excedentes"),
        ]
    )
    if report.blank_key_count:
        note += f"; {report.blank_key_count} com chave vazia fora da análise"
    return note


@_register(
    "mark_duplicates",
    "Marcar duplicados",
    DUPLICATES,
    [
        _DUP_COLUMNS,
        _DUP_NORMALIZE,
        Param("new_column", "Coluna de marcação", "new_column", "duplicidade"),
    ],
    lambda p: f"Marcar duplicados por {_names(p) or 'linha inteira'}",
    _add_columns("new_column"),
)
def _mark_duplicates(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    report = duplicates.find_duplicates(df, p["columns"], p["normalize"])
    groups = report.groups
    sizes = groups.map(groups.value_counts())
    order = groups.groupby(groups).cumcount() + 1
    labels = {
        row: f"Grupo {g} ({i} de {n})"
        for row, g, i, n in zip(
            groups.index.tolist(), groups.tolist(), order.tolist(), sizes.tolist(), strict=True
        )
    }
    result = df.copy(deep=False)
    result[p["new_column"].strip()] = object_series(
        [labels.get(row) for row in df.index.tolist()], df.index
    )
    return OpResult(result, note=_duplicate_note(report))


@_register(
    "remove_duplicates",
    "Remover duplicados",
    DUPLICATES,
    [_DUP_COLUMNS, _DUP_NORMALIZE, Param("keep", "Manter", "choice", "first", duplicates.KEEP)],
    lambda p: f"Remover duplicados por {_names(p) or 'linha inteira'}",
)
def _remove_duplicates(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    report = duplicates.find_duplicates(df, p["columns"], p["normalize"])
    drop = duplicates.surplus_rows(df, report, p["keep"])
    return OpResult(df.drop(index=drop), note=_duplicate_note(report))


# --- Correções manuais ----------------------------------------------------------------------

MANUAL = "Correção manual"


@_register(
    "remove_rows",
    "Remover registros escolhidos",
    MANUAL,
    [Param("rows", "Registros", "rows")],
    lambda p: f"Remover {amount(len(p['rows']), 'registro escolhido', 'registros escolhidos')}",
    portable=False,
)
def _remove_rows(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    return OpResult(df.drop(index=df.index.intersection(p["rows"])))


@_register(
    "set_value",
    "Corrigir célula",
    MANUAL,
    [
        Param("rows", "Registro", "rows"),
        COLUMN,
        Param(
            "value",
            "Novo valor",
            "value",
            None,
            optional=True,
            help="Vazio grava nulo. O valor entra como texto.",
        ),
    ],
    lambda p: f"Corrigir {p['column']} no registro {', '.join(map(str, p['rows']))}",
    portable=False,
)
def _set_value(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    targets = set(p["rows"])
    missing = targets.difference(df.index)
    if missing:
        raise OperationError(f"Registro {min(missing)} não existe mais nesta etapa.")
    name = p["column"]
    values = [
        p["value"] if row in targets else old
        for row, old in zip(df.index.tolist(), df[name].tolist(), strict=True)
    ]
    result = df.copy(deep=False)
    result[name] = object_series(values, df.index, name)
    return OpResult(result)


# --- Validações -----------------------------------------------------------------------------

VALIDATION = "Validações"

RULES = {
    "required": "Preenchimento obrigatório",
    "unique": "Valor único",
    "cpf": "CPF",
    "cnpj": "CNPJ (numérico e alfanumérico)",
    "cep": "CEP",
    "phone": "Telefone brasileiro",
    "email": "E-mail",
    "state": "UF",
    "date": "Data",
    "number": "Número",
    "length": "Tamanho máximo",
}

VALUE_RULES: dict[str, Callable[[Any], Outcome]] = {
    "cpf": brazil.check_cpf,
    "cnpj": brazil.check_cnpj,
    "cep": brazil.check_cep,
    "phone": lambda v: brazil.convert_phone(v, "digits"),
    "email": brazil.convert_email,
    "state": brazil.convert_state,
    "date": dates.parse_date,
    "number": numbers.parse_number,
}


@_register(
    "validate",
    "Validar coluna",
    VALIDATION,
    [
        COLUMNS,
        Param("rule", "Regra", "choice", "required", RULES),
        Param("limit", "Máximo de caracteres", "int", 255, show_if=("rule", ("length",))),
    ],
    lambda p: f"Validar {RULES[p['rule']].lower()}: {_names(p)}",
)
def _validate(df: pd.DataFrame, p: dict[str, Any]) -> OpResult:
    """Só registra inconsistências; os dados não mudam."""
    rule = p["rule"]
    problems: list[tuple] = []
    for name in p["columns"]:
        series = df[name]
        if rule == "required":
            problems += [
                (row, name, "Obrigatório vazio", ERROR, f"Campo {blank_kind(v)}", v, "")
                for row, v in series.items()
                if is_blank(v)
            ]
        elif rule == "unique":
            groups = duplicates.find_duplicates(df, [name]).groups
            problems += [
                (
                    row,
                    name,
                    "Valor repetido",
                    ERROR,
                    f"Repetido no grupo {group}",
                    series.at[row],
                    "",
                )
                for row, group in groups.items()
            ]
        elif rule == "length":
            limit = p["limit"]
            problems += convert_values(
                series,
                lambda v, limit=limit: (
                    Outcome(
                        v, f"Tem {len(format_value(v))} caracteres (máximo: {limit})", "Texto longo"
                    )
                    if len(format_value(v)) > limit
                    else Outcome(v)
                ),
            )[1]
        else:
            problems += convert_values(series, VALUE_RULES[rule])[1]
    return OpResult(
        df,
        make_issues(problems),
        note=amount(len(problems), "inconsistência encontrada", "inconsistências encontradas"),
    )
