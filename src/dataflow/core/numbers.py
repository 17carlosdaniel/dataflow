"""NÃºmeros e valores monetÃ¡rios com Decimal, sem passar por float."""

from __future__ import annotations

import re
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from typing import Any

from .values import WARNING, Outcome

INVALID = "NÃºmero invÃ¡lido"
AMBIGUOUS = "NÃºmero ambÃ­guo"

FORMATS = {
    "auto": "AutomÃ¡tico (sinaliza ambÃ­guos)",
    "br": "1.234,56",
    "us": "1,234.56",
}
ROUNDINGS = {
    "none": "NÃ£o arredondar (sinalizar excesso)",
    "half_up": "Meio para cima (comercial)",
    "half_even": "Meio para o par (bancÃ¡rio)",
    "down": "Truncar",
}
_ROUNDING_MODES = {"half_up": ROUND_HALF_UP, "half_even": ROUND_HALF_EVEN, "down": ROUND_DOWN}

_CURRENCY = re.compile(r"R\$|US\$|U\$|â‚¬|Â£|\$|\b(?:BRL|USD|EUR)\b", re.IGNORECASE)
_SPACES = re.compile(r"[\s\u00a0\u202f]+")
_BR = re.compile(r"^(?:\d+|[1-9]\d{0,2}(?:\.\d{3})+)(?:,\d+)?$")
_US = re.compile(r"^(?:\d+|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d+)?$")
_REAL_SYMBOLS = {"R$", "BRL"}


def _read(body: str, style: str) -> Decimal | None:
    if style == "br":
        return Decimal(body.replace(".", "").replace(",", ".")) if _BR.match(body) else None
    return Decimal(body.replace(",", "")) if _US.match(body) else None


def parse_number(value: Any, style: str = "auto", currency: str = "R$") -> Outcome:
    if isinstance(value, bool):
        return Outcome(value, "Valor lÃ³gico, nÃ£o numÃ©rico", INVALID)
    if isinstance(value, (int, Decimal)):
        return Outcome(Decimal(value))
    if isinstance(value, float):
        return Outcome(Decimal(repr(value)))
    if not isinstance(value, str):
        return Outcome(value, "NÃ£o Ã© um nÃºmero", INVALID)

    text = _SPACES.sub("", value)
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1]
    symbols = {symbol.upper() for symbol in _CURRENCY.findall(text)}
    if symbols:
        accepted = _REAL_SYMBOLS if currency.upper() in _REAL_SYMBOLS else {currency.upper()}
        if not symbols <= accepted:
            return Outcome(
                value,
                f"Moeda diferente da configurada ({currency or 'nenhuma'})",
                "Moeda divergente",
                suggestion="Trate cada moeda separadamente",
            )
        text = _CURRENCY.sub("", text)
    if len(text) > 1 and (text[0] in "+-" or text[-1] == "-"):
        if negative or (text[0] in "+-" and text[-1] == "-"):
            return Outcome(value, "Mais de um sinal", INVALID)
        negative = "-" in (text[0], text[-1])
        text = text.strip("+-")

    if re.fullmatch(r"\d+(?:[.,]\d+)?[eE][+-]?\d+", text):
        return Outcome(
            value,
            "NotaÃ§Ã£o cientÃ­fica: dÃ­gitos podem ter sido perdidos na origem",
            INVALID,
            suggestion="Recupere o valor completo na fonte",
        )
    if style == "auto":
        readings = {n for n in (_read(text, "br"), _read(text, "us")) if n is not None}
        if len(readings) > 1:
            low, high = sorted(readings)
            return Outcome(
                value,
                f"Pode ser {low} ou {high}",
                AMBIGUOUS,
                WARNING,
                "Escolha o formato de entrada",
            )
        number = readings.pop() if readings else None
    else:
        number = _read(text, style)
    if number is None:
        return Outcome(value, "NÃ£o segue o formato numÃ©rico esperado", INVALID)
    return Outcome(-number if negative else number)


def convert_number(
    value: Any,
    style: str,
    currency: str = "R$",
    places: int | None = None,
    rounding: str = "none",
    integer: bool = False,
) -> Outcome:
    parsed = parse_number(value, style, currency)
    if parsed.problem:
        return parsed
    number: Decimal = parsed.value
    if integer:
        places = 0
    if places is not None:
        quantum = Decimal(1).scaleb(-places)
        if rounding == "none":
            fixed = number.quantize(quantum, rounding=ROUND_DOWN)
            if fixed != number:
                return Outcome(
                    value,
                    f"Tem mais de {places} casas decimais",
                    "PrecisÃ£o excedida",
                    WARNING,
                    "Escolha um arredondamento ou mais casas",
                )
            number = fixed
        else:
            number = number.quantize(quantum, rounding=_ROUNDING_MODES[rounding])
    return Outcome(int(number)) if integer else Outcome(number)
