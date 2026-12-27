"""Documentos, telefones, CEP, UF e e-mail.

Tudo aqui é validação local de formato e dígitos verificadores. Nada comprova que
o documento, telefone ou endereço existe ou pertence a alguém.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, NamedTuple

from .values import INFO, WARNING, Outcome

OUTPUTS = {"keep": "Manter como está", "digits": "Sem pontuação", "mask": "Com máscara"}
PHONE_OUTPUTS = {
    "digits": "Somente dígitos (DDD + número)",
    "mask": "(11) 99999-9999",
    "international": "+5511999999999",
}

AREA_CODES = frozenset(
    [
        *range(11, 20),
        21,
        22,
        24,
        27,
        28,
        *range(31, 36),
        37,
        38,
        *range(41, 50),
        51,
        53,
        54,
        55,
        *range(61, 70),
        71,
        73,
        74,
        75,
        77,
        79,
        *range(81, 90),
        *range(91, 100),
    ]
)

STATES = {
    "AC": "Acre",
    "AL": "Alagoas",
    "AP": "Amapá",
    "AM": "Amazonas",
    "BA": "Bahia",
    "CE": "Ceará",
    "DF": "Distrito Federal",
    "ES": "Espírito Santo",
    "GO": "Goiás",
    "MA": "Maranhão",
    "MT": "Mato Grosso",
    "MS": "Mato Grosso do Sul",
    "MG": "Minas Gerais",
    "PA": "Pará",
    "PB": "Paraíba",
    "PR": "Paraná",
    "PE": "Pernambuco",
    "PI": "Piauí",
    "RJ": "Rio de Janeiro",
    "RN": "Rio Grande do Norte",
    "RS": "Rio Grande do Sul",
    "RO": "Rondônia",
    "RR": "Roraima",
    "SC": "Santa Catarina",
    "SP": "São Paulo",
    "SE": "Sergipe",
    "TO": "Tocantins",
}

_PUNCTUATION = re.compile(r"[.\-/\s]")
_EXTENSION = re.compile(r"\s*(?:ramal|ram\.?|ext\.?|r\.)\s*:?\s*(\d{1,6})$", re.IGNORECASE)
_EMAIL_LOCAL = re.compile(r"^[^\s@,;:<>()\[\]\\\"]+$")
_DOMAIN_LABEL = re.compile(r"^[^\W_](?:[\w-]*[^\W_])?$")


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _check_digit(body: str) -> str:
    """Módulo 11 com pesos de 2 a 9 da direita para a esquerda (CNPJ).

    O valor de cada caractere é o código ASCII menos 48, regra da Receita Federal que
    vale para CNPJ numérico e alfanumérico.
    """
    total = sum((ord(c) - 48) * (2 + i % 8) for i, c in enumerate(reversed(body)))
    rest = total % 11
    return "0" if rest < 2 else str(11 - rest)


def _cpf_check_digit(body: str) -> str:
    total = sum(int(c) * weight for weight, c in enumerate(reversed(body), start=2))
    rest = total % 11
    return "0" if rest < 2 else str(11 - rest)


def check_cpf(value: Any) -> Outcome:
    text = _PUNCTUATION.sub("", str(value))
    if not (text.isascii() and text.isdigit()):
        return Outcome(value, "CPF deve conter somente números", "CPF inválido")
    if len(text) != 11:
        hint = "Pode ter perdido zeros à esquerda; confira na fonte" if 8 <= len(text) < 11 else ""
        return Outcome(
            value, f"CPF com {len(text)} dígitos (esperado: 11)", "CPF inválido", suggestion=hint
        )
    if len(set(text)) == 1:
        return Outcome(value, "CPF com todos os dígitos iguais", "CPF inválido")
    first = _cpf_check_digit(text[:9])
    if text[9:] != first + _cpf_check_digit(text[:9] + first):
        return Outcome(value, "Dígitos verificadores não conferem", "CPF inválido")
    return Outcome(text)


def check_cnpj(value: Any) -> Outcome:
    text = _PUNCTUATION.sub("", str(value)).upper()
    if len(text) != 14:
        hint = (
            "Pode ter perdido zeros à esquerda; confira na fonte"
            if 11 <= len(text) < 14 and text.isdigit()
            else ""
        )
        return Outcome(
            value,
            f"CNPJ com {len(text)} caracteres (esperado: 14)",
            "CNPJ inválido",
            suggestion=hint,
        )
    if not re.fullmatch(r"[0-9A-Z]{12}[0-9]{2}", text):
        return Outcome(value, "CNPJ aceita letras só nas 12 primeiras posições", "CNPJ inválido")
    if len(set(text)) == 1:
        return Outcome(value, "CNPJ com todos os dígitos iguais", "CNPJ inválido")
    first = _check_digit(text[:12])
    if text[12:] != first + _check_digit(text[:12] + first):
        return Outcome(value, "Dígitos verificadores não conferem", "CNPJ inválido")
    return Outcome(text)


def check_cep(value: Any) -> Outcome:
    text = _PUNCTUATION.sub("", str(value))
    if not re.fullmatch(r"[0-9]{8}", text):
        return Outcome(
            value,
            "CEP deve ter 8 dígitos",
            "CEP inválido",
            suggestion="Pode ter perdido o zero à esquerda" if len(text) == 7 else "",
        )
    if text == "00000000":
        return Outcome(value, "CEP zerado", "CEP inválido")
    return Outcome(text)


_CHECKS = {"cpf": check_cpf, "cnpj": check_cnpj, "cep": check_cep}


def convert_document(value: Any, kind: str, output: str) -> Outcome:
    checked = _CHECKS[kind](value)
    if checked.problem or output == "keep":
        return checked if checked.problem else Outcome(value)
    text = checked.value
    if output == "mask":
        if kind == "cpf":
            text = f"{text[:3]}.{text[3:6]}.{text[6:9]}-{text[9:]}"
        elif kind == "cnpj":
            text = f"{text[:2]}.{text[2:5]}.{text[5:8]}/{text[8:12]}-{text[12:]}"
        else:
            text = f"{text[:5]}-{text[5:]}"
    return Outcome(text)


class Phone(NamedTuple):
    area: str = ""
    number: str = ""
    extension: str = ""
    problem: str | None = None
    category: str = "Telefone inválido"
    severity: str = "erro"
    suggestion: str = ""


def parse_phone(value: Any) -> Phone:
    text = str(value).strip()
    extension = ""
    if match := _EXTENSION.search(text):
        extension, text = match.group(1), text[: match.start()].strip()
    if re.search(r"\d\s*[/;,|]\s*[\d(+]", text):
        return Phone(
            problem="Mais de um telefone na mesma célula",
            suggestion="Separe a coluna antes de padronizar",
        )
    if re.search(r"[^\d\s()+.\-]", text) or not re.search(r"[0-9]", text):
        return Phone(problem="Contém caracteres que não fazem parte de um telefone")
    digits = re.sub(r"[^0-9]", "", text)
    if text.lstrip("( ").startswith("+"):
        if not digits.startswith("55"):
            return Phone(
                problem="Telefone internacional mantido como está",
                category="Telefone internacional",
                severity=INFO,
            )
        digits = digits[2:]
    elif len(digits) in (12, 13) and digits.startswith("55"):
        digits = digits[2:]
    elif re.fullmatch(r"0[3589]00\d{6,7}", digits):
        return Phone(number=digits, extension=extension)
    elif len(digits) in (11, 12) and digits.startswith("0"):
        digits = digits[1:]

    if len(digits) in (8, 9):
        return Phone(
            problem="Telefone sem DDD",
            category="Telefone incompleto",
            suggestion="Obtenha o DDD na fonte; ele não é presumido",
        )
    if len(digits) not in (10, 11):
        return Phone(problem=f"Quantidade de dígitos inesperada ({len(digits)})")
    area, number = digits[:2], digits[2:]
    if int(area) not in AREA_CODES:
        return Phone(problem=f"DDD {area} não existe")
    if len(number) == 9 and number[0] != "9":
        return Phone(problem="Celular com 9 dígitos deve começar com 9")
    if len(number) == 8 and number[0] not in "2345":
        if number[0] in "6789":
            return Phone(
                problem="Celular possivelmente sem o nono dígito",
                category="Telefone incompleto",
                severity=WARNING,
                suggestion="Confirme o número; nenhum dígito é acrescentado",
            )
        return Phone(problem="Prefixo de telefone fixo inválido")
    return Phone(area, number, extension)


def convert_phone(value: Any, output: str, keep_extension: bool = True) -> Outcome:
    phone = parse_phone(value)
    if phone.problem:
        return Outcome(value, phone.problem, phone.category, phone.severity, phone.suggestion)
    if not phone.area:
        text = phone.number
        if output == "mask":
            text = f"{text[:4]} {text[4:7]} {text[7:]}"
    elif output == "mask":
        text = f"({phone.area}) {phone.number[:-4]}-{phone.number[-4:]}"
    elif output == "international":
        text = f"+55{phone.area}{phone.number}"
    else:
        text = phone.area + phone.number
    if phone.extension and keep_extension:
        text += f" ramal {phone.extension}"
    return Outcome(text)


def convert_email(value: Any, lowercase_local: bool = True) -> Outcome:
    text = str(value).strip()
    local, at, domain = text.rpartition("@")
    labels = domain.split(".")
    if not at or "@" in local:
        return Outcome(value, "E-mail deve ter exatamente um @", "E-mail inválido")
    if (
        not _EMAIL_LOCAL.match(local)
        or len(local) > 64
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
    ):
        return Outcome(value, "Parte antes do @ inválida", "E-mail inválido")
    if len(labels) < 2 or len(labels[-1]) < 2 or not all(_DOMAIN_LABEL.match(x) for x in labels):
        return Outcome(value, "Domínio inválido", "E-mail inválido")
    return Outcome(f"{local.lower() if lowercase_local else local}@{domain.lower()}")


_STATE_LOOKUP = {strip_accents(name).lower(): code for code, name in STATES.items()} | {
    code.lower(): code for code in STATES
}


def convert_state(value: Any) -> Outcome:
    key = " ".join(strip_accents(str(value)).lower().split())
    code = _STATE_LOOKUP.get(key)
    return Outcome(code) if code else Outcome(value, "UF não reconhecida", "UF inválida")
