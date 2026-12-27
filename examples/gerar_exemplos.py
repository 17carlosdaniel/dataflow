"""Gera as bases sintéticas desta pasta e, sob pedido, bases maiores para medir desempenho.

    python examples/gerar_exemplos.py                  recria clientes_a.csv e clientes_b.csv
    python examples/gerar_exemplos.py 100000 saida.csv cria uma base com 100 mil registros

Nomes, documentos, telefones e e-mails são inventados. Os CPFs têm dígitos verificadores
coerentes só para exercitar a validação; não foram obtidos de pessoas.
"""

import csv
import random
import sys
from pathlib import Path

FIRST = ["Ana", "Bruno", "Carla", "Diego", "Élida", "Fábio", "Gisele", "Heitor", "Íris", "João"]
LAST = ["Silva", "Souza", "Araújo", "Conceição", "Gonçalves", "Lima", "Moraes", "Peixoto"]
CITIES = [("Campinas", "SP"), ("São Paulo", "SP"), ("Natal", "RN"), ("Goiânia", "GO")]
HEADER = [
    "codigo",
    "nome",
    "cpf",
    "telefone",
    "email",
    "cidade",
    "uf",
    "cadastro",
    "valor",
    "status",
]


def cpf(rng: random.Random) -> str:
    digits = [rng.randrange(10) for _ in range(9)]
    for _ in range(2):
        total = sum(d * w for d, w in zip(digits, range(len(digits) + 1, 1, -1), strict=True))
        digits.append(0 if total % 11 < 2 else 11 - total % 11)
    text = "".join(map(str, digits))
    return f"{text[:3]}.{text[3:6]}.{text[6:9]}-{text[9:]}"


def money(cents: int) -> str:
    whole = f"{cents // 100:,}".replace(",", ".")
    return f"R$ {whole},{cents % 100:02d}"


def record(number: int, rng: random.Random) -> list[str]:
    first, last = rng.choice(FIRST), rng.choice(LAST)
    city, state = rng.choice(CITIES)
    mobile = f"9{rng.randrange(10**7, 10**8)}"
    phone = rng.choice([f"(11) {mobile[:5]}-{mobile[5:]}", f"11{mobile}", f"+55 11 {mobile}"])
    return [
        f"{number:06d}",
        f"{first} {last}",
        cpf(rng),
        phone,
        f"{first}.{last}{number}@exemplo.com.br".lower(),
        city,
        state,
        f"{rng.randrange(13, 29):02d}/{rng.randrange(1, 13):02d}/{rng.randrange(2015, 2026)}",
        money(rng.randrange(100, 5_000_000)),
        rng.choice(["Ativo", "Inativo"]),
    ]


def dirty_sample() -> tuple[list[list[str]], list[list[str]]]:
    """Base A com problemas conhecidos e base B com alterações conhecidas (tests/test_acceptance)."""
    rng = random.Random(2025)
    base_a = [record(n, rng) for n in range(1, 41)]
    base_a[0][1] = "   MARIA    DA SILVA  "
    base_a[1][1] = "joão  dos santos"
    base_a[2][3] = "99999-9999"
    base_a[3][3] = ""
    base_a[4][3] = "(20) 98888-7777"
    base_a[5][7] = "31/02/2025"
    base_a[6][7] = "29/02/2023"
    base_a[7][7] = "03/04/2025"
    base_a[8][4] = "SEM.ARROBA.exemplo.com"
    base_a[9][4] = "Joana@Exemplo.COM.BR"
    base_a[10][2] = "111.111.111-11"
    base_a[11][2] = ""
    base_a[12][2] = ""
    base_a[13][8] = "R$ 1.250,90"
    base_a[14][4] = ""
    base_a[15][3] = "+1 212 555 0100"
    base_a.append(list(base_a[19]))
    base_a.append(list(base_a[20]))
    duplicate = list(base_a[21])
    duplicate[1] = duplicate[1].upper()
    duplicate[4] = ""
    base_a.append(duplicate)

    base_b = [list(row) for row in base_a[:40]]
    base_b[24][5:7] = ["São Paulo", "SP"] if base_b[24][5] != "São Paulo" else ["Natal", "RN"]
    base_b[25][9] = "Ativo" if base_b[25][9] == "Inativo" else "Inativo"
    base_b[26][8] = "R$ 9.999,99"
    del base_b[38:40]
    base_b += [record(n, rng) for n in (101, 102, 103)]
    return base_a, base_b


def write(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(header)
        writer.writerows(rows)


def main() -> None:
    if len(sys.argv) == 3:
        rng = random.Random(1)
        write(Path(sys.argv[2]), HEADER, [record(n, rng) for n in range(1, int(sys.argv[1]) + 1)])
        return
    folder = Path(__file__).parent
    base_a, base_b = dirty_sample()
    write(folder / "clientes_a.csv", HEADER, base_a)
    renamed = ["nome_completo" if name == "nome" else name for name in HEADER]
    write(folder / "clientes_b.csv", renamed, base_b)


if __name__ == "__main__":
    main()
