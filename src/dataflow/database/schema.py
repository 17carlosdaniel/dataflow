"""Estrutura de tabelas, tipos SQL e conversão de valores para o destino."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import pandas as pd

from ..core.dates import parse_date
from ..core.numbers import parse_number
from ..core.quality import storage_type
from ..core.values import Outcome, format_value, is_blank, is_null


class DatabaseError(Exception):
    """Falha de banco já descrita para o usuário, sem credenciais."""


@dataclass(frozen=True)
class SqlType:
    logical: str
    length: int | None = None
    precision: int | None = None
    scale: int | None = None


@dataclass
class ColumnInfo:
    name: str
    declared: str
    type: SqlType
    nullable: bool = True
    has_default: bool = False
    generated: bool = False


@dataclass
class ForeignKey:
    columns: list[str]
    schema: str
    table: str
    target_columns: list[str]


@dataclass
class TableInfo:
    schema: str
    name: str
    columns: list[ColumnInfo]
    primary_key: list[str] = field(default_factory=list)
    uniques: list[list[str]] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    triggers: list[str] = field(default_factory=list)
    has_checks: bool = False

    def column(self, name: str) -> ColumnInfo | None:
        return next((c for c in self.columns if c.name == name), None)


# Tipos oferecidos ao criar tabelas; NUMERIC e VARCHAR aceitam tamanho.
CREATE_TYPES = ["TEXT", "INTEGER", "BIGINT", "NUMERIC", "BOOLEAN", "DATE", "TIMESTAMP"]
_CREATE_TYPE = re.compile(
    r"^(TEXT|INTEGER|BIGINT|NUMERIC(\(\d{1,3}(,\d{1,3})?\))?|VARCHAR\(\d{1,8}\)|BOOLEAN|DATE|TIMESTAMP)$"
)

RULES = {
    "direct": "Direta",
    "date_dmy": "Data DD/MM/AAAA",
    "date_mdy": "Data MM/DD/AAAA",
    "number_br": "Número 1.234,56",
    "number_us": "Número 1,234.56",
    "local_zone": "Assumir fuso deste computador",
}

_LIMITS = {"smallint": 2**15, "integer": 2**31, "bigint": 2**63}


def check_create_type(text: str) -> str:
    """Só tipos conhecidos chegam ao CREATE TABLE; nada digitado vira SQL livre."""
    normalized = re.sub(r"\s+", "", text).upper()
    if not _CREATE_TYPE.match(normalized):
        raise DatabaseError(f"Tipo não suportado para criação: {text}")
    return normalized


def parse_declared_type(declared: str, sqlite: bool) -> SqlType:
    text = declared.strip().lower()
    match = re.match(r"^([^(]*)(?:\((\d+)(?:\s*,\s*(\d+))?\))?(.*)$", text)
    base, first, second, rest = match.groups() if match else (text, None, None, "")
    base = (base + rest).strip()
    size = int(first) if first else None
    if base in ("date",):
        return SqlType("date")
    if base in ("timestamp with time zone", "timestamptz"):
        return SqlType("timestamptz")
    if base.startswith("timestamp") or base == "datetime":
        return SqlType("timestamp")
    if base in ("boolean", "bool"):
        return SqlType("boolean")
    if sqlite:
        # Mesma ordem de regras de afinidade da documentação do SQLite.
        if "int" in base:
            return SqlType("bigint")
        if any(part in base for part in ("char", "clob", "text")):
            return SqlType("text", length=size)
        if "blob" in base or not base:
            return SqlType("other")
        if any(part in base for part in ("real", "floa", "doub")):
            return SqlType("real")
        return SqlType("numeric", precision=size, scale=int(second or 0) if first else None)
    if base in ("smallint", "integer", "bigint"):
        return SqlType(base)
    if base in ("numeric", "decimal"):
        return SqlType("numeric", precision=size, scale=int(second or 0) if first else None)
    if base in ("real", "double precision"):
        return SqlType("real")
    if base in ("text", "character varying", "varchar", "character", "char", "citext"):
        return SqlType("text", length=size)
    return SqlType("other")


def suggest_type(series: pd.Series) -> str:
    """Tipo SQL para os valores como estão agora. Texto continua TEXT, mesmo com dígitos."""
    values = series.tolist()
    kind = storage_type(values)
    if kind == "integer":
        largest = max(abs(v) for v in values if not is_blank(v))
        return "INTEGER" if largest < 2**31 else "BIGINT" if largest < 2**63 else "NUMERIC"
    if kind == "decimal":
        digits = [Decimal(v).as_tuple() for v in values if not is_blank(v)]
        scale = max(max(-d.exponent, 0) for d in digits)
        whole = max(max(len(d.digits) + d.exponent, 1) for d in digits)
        return f"NUMERIC({max(whole + scale, 12)},{scale})"
    return {"boolean": "BOOLEAN", "date": "DATE", "datetime": "TIMESTAMP"}.get(kind, "TEXT")


_PLAIN_INT = re.compile(r"^-?(0|[1-9]\d*)$")
_PLAIN_DECIMAL = re.compile(r"^-?(0|[1-9]\d*)(\.\d+)?$")
_TYPE = "Tipo incompatível"


def convert_cell(value: Any, target: SqlType, rule: str, sqlite: bool) -> Outcome:
    """Converte um valor para o tipo de destino ou explica por que ele seria alterado.

    Nada é truncado, arredondado nem trocado por nulo: o que não cabe é rejeitado.
    """
    if is_null(value):
        return Outcome(None)
    kind = target.logical
    if kind in ("text", "other"):
        return _to_text(value, target, sqlite)
    if isinstance(value, str) and is_blank(value):
        return Outcome(
            value,
            "Texto vazio não cabe neste tipo",
            _TYPE,
            suggestion="Use “Converter vazios em nulo” antes de migrar",
        )
    if kind == "boolean":
        if isinstance(value, bool) or (isinstance(value, int) and value in (0, 1)):
            return Outcome(bool(value))
        return Outcome(
            value, "Não é um valor lógico", _TYPE, suggestion="Converta para verdadeiro/falso"
        )
    if kind in ("date", "timestamp", "timestamptz"):
        return _to_moment(value, kind, rule)
    return _to_number(value, target, rule, sqlite)


def _to_text(value: Any, target: SqlType, sqlite: bool) -> Outcome:
    text = format_value(value)
    if target.length is not None and len(text) > target.length:
        return Outcome(
            value, f"Tem {len(text)} caracteres (máximo: {target.length})", "Texto longo"
        )
    if "\x00" in text:
        return Outcome(value, "Contém caractere nulo (\\0)", _TYPE)
    return Outcome(text)


def _to_moment(value: Any, kind: str, rule: str) -> Outcome:
    if isinstance(value, dt.date):
        moment = value
    elif isinstance(value, str):
        order = {"date_dmy": "dmy", "date_mdy": "mdy"}.get(rule, "ymd")
        parsed = parse_date(value, order)
        if parsed.problem:
            return Outcome(
                value,
                parsed.problem,
                _TYPE,
                suggestion="Padronize a coluna ou escolha a regra de data",
            )
        moment = parsed.value
    else:
        return Outcome(value, "Não é uma data", _TYPE)
    has_time = isinstance(moment, dt.datetime)
    if kind == "date":
        if has_time and moment.timetz() != dt.time():
            return Outcome(value, "O horário seria perdido em DATE", _TYPE)
        return Outcome(moment.date() if has_time else moment)
    if not has_time:
        moment = dt.datetime.combine(moment, dt.time())
    if kind == "timestamp" and moment.tzinfo:
        return Outcome(value, "O fuso seria perdido em TIMESTAMP sem fuso", _TYPE)
    if kind == "timestamptz" and not moment.tzinfo:
        if rule != "local_zone":
            return Outcome(
                value,
                "Sem fuso: o banco assumiria o da sessão",
                _TYPE,
                suggestion="Escolha a regra “Assumir fuso deste computador”",
            )
        moment = moment.astimezone()
    return Outcome(moment)


def _to_number(value: Any, target: SqlType, rule: str, sqlite: bool) -> Outcome:
    integer = target.logical in _LIMITS
    if isinstance(value, str):
        text = value.strip()
        if re.match(r"^-?0\d", text):
            return Outcome(
                value,
                "Zeros à esquerda seriam perdidos",
                _TYPE,
                suggestion="Use TEXT para identificadores",
            )
        if rule in ("number_br", "number_us"):
            parsed = parse_number(text, rule[-2:])
            if parsed.problem:
                return Outcome(value, parsed.problem, _TYPE)
            number = parsed.value
        elif (_PLAIN_INT if integer else _PLAIN_DECIMAL).match(text):
            number = Decimal(text)
        else:
            return Outcome(
                value,
                "Texto não numérico"
                if not any(c.isdigit() for c in text)
                else "Formato numérico não reconhecido",
                _TYPE,
                suggestion="Converta a coluna para número ou escolha a regra",
            )
    elif isinstance(value, (int, Decimal, float)):
        number = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    else:
        return Outcome(value, "Não é um número", _TYPE)

    if integer:
        if number != number.to_integral_value():
            return Outcome(value, "As casas decimais seriam perdidas", _TYPE)
        limit = _LIMITS[target.logical]
        if not -limit <= number < limit:
            return Outcome(value, f"Fora do intervalo de {target.logical.upper()}", _TYPE)
        return Outcome(int(number))
    digits = number.normalize().as_tuple()
    decimals = max(-digits.exponent, 0)
    whole = max(len(digits.digits) + digits.exponent, 0)
    if target.scale is not None and decimals > target.scale:
        return Outcome(value, f"Tem {decimals} casas decimais (máximo: {target.scale})", "Precisão")
    if target.precision is not None and whole > target.precision - (target.scale or 0):
        return Outcome(value, "Número maior que a precisão da coluna", "Precisão")
    if sqlite and whole <= 19 and not decimals and abs(number) < 2**63:
        return Outcome(number)
    if (sqlite or target.logical == "real") and len(digits.digits) > 15:
        return Outcome(
            value,
            "Mais de 15 dígitos: o destino guardaria um valor aproximado",
            "Precisão",
            suggestion="Use TEXT para preservar todos os dígitos",
        )
    return Outcome(number)
