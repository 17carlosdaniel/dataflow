"""Interpretação de datas sem adivinhar dia e mês."""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from typing import Any

from .values import WARNING, Outcome

INVALID = "Data inválida"
AMBIGUOUS = "Data ambígua"

_DATE = re.compile(
    r"^(\d{1,4})([/.\-])(\d{1,2})\2(\d{1,4})"
    r"(?:[ T]+(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,6}))?)?)?"
    r"\s*(Z|[+-]\d{2}:?\d{2})?$"
)
_SERIAL = re.compile(r"^\d{1,7}(?:[.,]\d+)?$")
_EXCEL_EPOCH = dt.datetime(1899, 12, 30)

ORDERS = {
    "auto": "Automática (sinaliza ambíguas)",
    "dmy": "Dia/mês/ano",
    "mdy": "Mês/dia/ano",
    "ymd": "Ano-mês-dia",
}
OUTPUTS = {
    "typed": "Data (AAAA-MM-DD, preserva horário)",
    "date": "Somente data (AAAA-MM-DD)",
    "text_br": "Texto DD/MM/AAAA",
    "text_iso": "Texto AAAA-MM-DD",
}


def looks_like_date(text: str) -> bool:
    return bool(_DATE.match(text.strip()))


def _timezone(text: str | None) -> dt.timezone | None:
    if not text:
        return None
    if text == "Z":
        return dt.UTC
    digits = text[1:].replace(":", "")
    offset = dt.timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return dt.timezone(-offset if text[0] == "-" else offset)


def parse_date(value: Any, order: str = "auto", excel_serial: bool = False) -> Outcome:
    """Converte para date ou datetime. Em caso de problema devolve o valor original."""
    if isinstance(value, dt.date):
        return Outcome(value)
    text = value.strip() if isinstance(value, str) else str(value)
    if excel_serial and not isinstance(value, bool) and _SERIAL.match(text):
        return _parse_serial(value, text)
    match = _DATE.match(text)
    if not match:
        return Outcome(value, "Formato de data não reconhecido", INVALID)
    first, _, second, third, hour, minute, second_, fraction, zone = match.groups()

    if len(first) == 4 and len(third) <= 2:
        year, month, day = int(first), int(second), int(third)
    elif len(first) <= 2 and len(third) == 4:
        a, b, year = int(first), int(second), int(third)
        if order == "ymd":
            return Outcome(value, "Fora do formato escolhido (ano-mês-dia)", INVALID)
        if order == "auto":
            if a <= 12 and b <= 12 and a != b:
                return Outcome(
                    value,
                    f"Pode ser {a:02d}/{b:02d} ou {b:02d}/{a:02d}: dia e mês não são distinguíveis",
                    AMBIGUOUS,
                    WARNING,
                    "Escolha o formato de entrada (dia/mês ou mês/dia)",
                )
            order = "mdy" if a <= 12 < b else "dmy"
        day, month = (a, b) if order == "dmy" else (b, a)
    else:
        return Outcome(
            value,
            "Ano com dois dígitos ou incompleto",
            INVALID,
            suggestion="Informe o ano completo",
        )

    try:
        date = dt.date(year, month, day)
        if hour is None:
            return Outcome(date) if not zone else Outcome(value, "Fuso sem horário", INVALID)
        time = dt.time(
            int(hour),
            int(minute),
            int(second_ or 0),
            int((fraction or "0").ljust(6, "0")),
            tzinfo=_timezone(zone),
        )
    except ValueError:
        return Outcome(
            value,
            "Data ou horário inexistente no calendário",
            INVALID,
            suggestion="Confira na fonte original",
        )
    return Outcome(dt.datetime.combine(date, time))


def _parse_serial(value: Any, text: str) -> Outcome:
    number = Decimal(text.replace(",", "."))
    # Antes de 01/03/1900 o Excel conta um 29/02/1900 que não existiu.
    if not 61 <= number < 2958466:
        return Outcome(value, "Número fora do intervalo de datas do Excel", INVALID)
    days = int(number)
    seconds = round((number - days) * 86400)
    moment = _EXCEL_EPOCH + dt.timedelta(days=days, seconds=seconds)
    return Outcome(moment if seconds else moment.date())


def convert_date(
    value: Any, order: str, output: str, excel_serial: bool = False, drop_time: bool = False
) -> Outcome:
    parsed = parse_date(value, order, excel_serial)
    if parsed.problem:
        return parsed
    moment = parsed.value
    has_time = isinstance(moment, dt.datetime)
    if output == "typed":
        return parsed
    if output == "text_br":
        text = moment.strftime("%d/%m/") + f"{moment.year:04d}"
        if has_time:
            text += " " + moment.timetz().isoformat()
        return Outcome(text)
    if output == "text_iso":
        return Outcome(moment.isoformat(sep=" ") if has_time else moment.isoformat())
    if has_time:
        if moment.time() != dt.time() and not drop_time:
            return Outcome(
                value,
                "Contém horário, que seria perdido",
                "Perda de informação",
                WARNING,
                "Preserve o horário ou autorize o descarte",
            )
        return Outcome(moment.date())
    return parsed
