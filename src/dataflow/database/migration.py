"""Simulação e execução de migrações.

A simulação só lê o destino. A execução refaz as mesmas verificações dentro da transação,
grava, relê o que gravou e só então confirma.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from ..core.tasks import CancelledError, TaskContext
from ..core.values import ERROR, convert_values, make_issues
from .base import Database
from .schema import (
    ColumnInfo,
    DatabaseError,
    TableInfo,
    check_create_type,
    convert_cell,
    parse_declared_type,
)

MODES = {
    "create": "Criar nova tabela",
    "insert": "Inserir em tabela existente",
    "update": "Atualizar por chave",
    "upsert": "Inserir ou atualizar por chave",
}


@dataclass
class ColumnMap:
    source: str
    target: str
    type: str = "TEXT"  # usado apenas ao criar a tabela
    rule: str = "direct"
    nullable: bool = True


@dataclass
class MigrationPlan:
    schema: str
    table: str
    mode: str
    columns: list[ColumnMap]
    key: list[str] = field(default_factory=list)  # nomes no destino
    skip_rejected: bool = False
    atomic: bool = True
    batch_size: int = 1000
    keep_when_null: bool = True


@dataclass
class Simulation:
    destination: str
    schema: str
    table: str
    mode: str
    total: int
    inserts: list[int]
    updates: list[int]
    ignored: list[int]
    rejected: list[int]
    issues: pd.DataFrame
    blockers: list[str]
    warnings: list[str]
    operations: list[str]
    conversions: list[str]
    rows: list[tuple] = field(repr=False, default_factory=list)
    info: TableInfo | None = None

    @property
    def valid(self) -> int:
        return len(self.inserts) + len(self.updates)

    def can_run(self, plan: MigrationPlan) -> bool:
        return not self.blockers and self.valid > 0 and (plan.skip_rejected or not self.rejected)


@dataclass
class MigrationResult:
    state: str
    inserted: int = 0
    updated: int = 0
    ignored: int = 0
    rejected: int = 0
    confirmed: int = 0
    duration: float = 0.0
    error: str = ""
    destination_count: int | None = None
    issues: pd.DataFrame | None = None
    notes: list[str] = field(default_factory=list)


COMMITTED = "Confirmada (COMMIT)"
ROLLED_BACK = "Desfeita (ROLLBACK)"
PARTIAL = "Parcial: lotes anteriores confirmados"
NOT_STARTED = "Não executada"


def _planned_info(db: Database, plan: MigrationPlan) -> TableInfo:
    columns = []
    for item in plan.columns:
        kind = check_create_type(item.type)
        columns.append(
            ColumnInfo(
                item.target,
                kind,
                parse_declared_type(kind, db.kind == "sqlite"),
                nullable=item.nullable and item.target not in plan.key,
            )
        )
    return TableInfo(plan.schema, plan.table, columns, primary_key=list(plan.key))


def _create_sql(db: Database, plan: MigrationPlan) -> str:
    columns = [(c.target, c.type, c.nullable and c.target not in plan.key) for c in plan.columns]
    return db.create_table_sql(plan.schema, plan.table, columns, plan.key)


def _insert_sql(db: Database, plan: MigrationPlan) -> str:
    names = ", ".join(db.quote(c.target) for c in plan.columns)
    marks = ", ".join([db.placeholder] * len(plan.columns))
    return f"INSERT INTO {db.qualified(plan.schema, plan.table)} ({names}) VALUES ({marks})"


def _update_sql(db: Database, plan: MigrationPlan, targets: list[str]) -> str:
    changes = ", ".join(
        f"{db.quote(t)} = COALESCE({db.placeholder}, {db.quote(t)})"
        if plan.keep_when_null
        else f"{db.quote(t)} = {db.placeholder}"
        for t in targets
    )
    condition = " AND ".join(f"{db.quote(k)} = {db.placeholder}" for k in plan.key)
    return f"UPDATE {db.qualified(plan.schema, plan.table)} SET {changes} WHERE {condition}"


def convert_rows(
    df: pd.DataFrame, columns: list[ColumnMap], info: TableInfo, sqlite: bool
) -> tuple[list[tuple], list[tuple]]:
    """Converte todas as colunas mapeadas; devolve as linhas e os problemas encontrados."""
    converted, problems = [], []
    for item in columns:
        target = info.column(item.target).type
        values, found = convert_values(
            df[item.source],
            lambda v, target=target, rule=item.rule: convert_cell(v, target, rule, sqlite),
            skip_blank=False,
        )
        converted.append(values.tolist())
        problems += found
    return list(zip(*converted, strict=True)), problems


def _check_structure(
    db: Database, plan: MigrationPlan, existing: TableInfo | None, df: pd.DataFrame
) -> tuple[TableInfo, list[str]]:
    if not plan.table.strip():
        raise DatabaseError("Informe a tabela de destino.")
    if not plan.columns:
        raise DatabaseError("Mapeie ao menos uma coluna.")
    absent = [c.source for c in plan.columns if c.source not in df.columns]
    if absent:
        raise DatabaseError(f"A coluna de origem “{absent[0]}” não existe.")
    targets = [c.target for c in plan.columns]
    repeated = [t for t, n in Counter(targets).items() if n > 1]
    if repeated:
        raise DatabaseError(f"Mais de uma coluna mapeada para “{repeated[0]}”.")
    blockers: list[str] = []
    if plan.mode == "create":
        if existing:
            blockers.append(f"A tabela “{plan.table}” já existe. Ela não será substituída.")
        unknown = [k for k in plan.key if k not in targets]
        if unknown:
            raise DatabaseError(f"A chave “{unknown[0]}” não está entre as colunas mapeadas.")
        return _planned_info(db, plan), blockers
    if existing is None:
        raise DatabaseError(f"A tabela “{plan.table}” não existe no destino.")
    for target in targets:
        column = existing.column(target)
        if column is None:
            raise DatabaseError(f"A coluna de destino “{target}” não existe.")
        if column.generated:
            blockers.append(f"“{target}” é calculada pelo banco e não recebe valores.")
    if plan.mode in ("update", "upsert"):
        if not plan.key:
            blockers.append("Escolha a chave usada para localizar os registros.")
        missing = [k for k in plan.key if k not in targets]
        if missing:
            blockers.append(f"A chave “{missing[0]}” precisa estar mapeada.")
        if plan.mode == "update" and set(targets) <= set(plan.key):
            blockers.append("Nenhuma coluna além da chave foi mapeada para atualização.")
    if plan.mode in ("insert", "upsert"):
        blockers += [
            f"Coluna obrigatória sem origem: “{c.name}”"
            for c in existing.columns
            if not c.nullable and not c.has_default and not c.generated and c.name not in targets
        ]
    return existing, blockers


def _missing_privileges(db: Database, plan: MigrationPlan) -> list[str]:
    check = getattr(db, "missing_privileges", None)
    if check is None:
        return []
    needed = {
        "create": [],
        "insert": ["SELECT", "INSERT"],
        "update": ["SELECT", "UPDATE"],
        "upsert": ["SELECT", "INSERT", "UPDATE"],
    }[plan.mode]
    missing = check(plan.schema, None if plan.mode == "create" else plan.table, needed)
    return [f"O usuário do banco não tem permissão {name}." for name in missing]


def simulate(
    db: Database, df: pd.DataFrame, plan: MigrationPlan, context: TaskContext | None = None
) -> Simulation:
    """Verifica a migração inteira sem escrever no destino."""
    context = context or TaskContext()
    existing = db.table_info(plan.schema, plan.table)
    info, blockers = _check_structure(db, plan, existing, df)
    blockers += _missing_privileges(db, plan)
    sqlite = db.kind == "sqlite"
    row_ids = df.index.tolist()
    targets = [c.target for c in plan.columns]
    source_of = {c.target: c.source for c in plan.columns}
    position = {t: i for i, t in enumerate(targets)}

    context.progress(0, 4, "Convertendo valores")
    rows, problems = convert_rows(df, plan.columns, info, sqlite)
    bad = {p[0] for p in problems}

    def reject(
        at: int, column: str, category: str, reason: str, value: Any, hint: str = ""
    ) -> None:
        bad.add(row_ids[at])
        problems.append((row_ids[at], column, category, ERROR, reason, value, hint))

    def key_values(group: list[str]) -> list[tuple | None]:
        """Chave de cada registro; None quando alguma parte é nula (nulos não conflitam)."""
        spots = [position[name] for name in group]
        keys = [tuple(row[i] for i in spots) for row in rows]
        return [
            None if row_ids[at] in bad or any(v is None for v in item) else item
            for at, item in enumerate(keys)
        ]

    context.progress(1, 4, "Localizando registros no destino")
    updates: set[int] = set()
    ignored: list[int] = []
    if plan.mode in ("update", "upsert") and not blockers:
        keys = key_values(plan.key)
        found = db.existing_keys(info, plan.key, [k for k in keys if k], context)
        label = ", ".join(plan.key)
        for at, item in enumerate(keys):
            if row_ids[at] in bad:
                continue
            if item is None:
                reject(at, label, "Chave vazia", "Sem chave não é possível localizar", None)
                continue
            matches = found.get(tuple(db.canonical(v) for v in item), 0)
            if matches > 1:
                reject(
                    at,
                    label,
                    "Chave repetida no destino",
                    f"A chave localiza {matches} registros",
                    _show(item),
                )
            elif matches == 1:
                updates.add(at)
            elif plan.mode == "update":
                ignored.append(at)

    context.progress(2, 4, "Verificando nulos e restrições")
    skipped = set(ignored)
    for name in targets:
        column = info.column(name)
        if column.nullable:
            continue
        spot = position[name]
        for at, row in enumerate(rows):
            if (
                row[spot] is None
                and at not in skipped
                and not (at in updates and plan.keep_when_null)
                and row_ids[at] not in bad
            ):
                reject(at, source_of[name], "Nulo não permitido", f"“{name}” não aceita nulo", None)

    groups = [("chave primária", info.primary_key), *(("valor único", u) for u in info.uniques)]
    if plan.mode in ("update", "upsert"):
        groups.append(("chave da migração", plan.key))
    checked: list[list[str]] = []
    for label, group in groups:
        if not group or group in checked or any(name not in position for name in group):
            continue
        checked.append(group)
        keys = key_values(group)
        canonical = [k and tuple(db.canonical(v) for v in k) for k in keys]
        repeated = {k for k, n in Counter(c for c in canonical if c).items() if n > 1}
        found = Counter()
        if existing and not blockers:
            fresh = [
                k for at, k in enumerate(keys) if k and at not in updates and at not in skipped
            ]
            found = db.existing_keys(info, group, fresh, context)
        column = ", ".join(source_of[name] for name in group)
        for at, item in enumerate(canonical):
            if item is None or at in skipped:
                continue
            if item in repeated:
                reject(
                    at,
                    column,
                    "Conflito de chave",
                    f"Repetido na origem ({label})",
                    _show(keys[at]),
                    "Trate os duplicados antes",
                )
            elif at not in updates and found.get(item):
                reject(
                    at,
                    column,
                    "Conflito de chave",
                    f"Já existe no destino ({label})",
                    _show(keys[at]),
                    "Use “Inserir ou atualizar” se for o mesmo registro",
                )

    context.progress(3, 4, "Verificando referências")
    if existing and not blockers:
        for link in info.foreign_keys:
            if any(name not in position for name in link.columns):
                continue
            parent = db.table_info(link.schema, link.table)
            if parent is None:
                blockers.append(f"A tabela referenciada “{link.table}” não existe.")
                continue
            keys = key_values(link.columns)
            found = db.existing_keys(parent, link.target_columns, [k for k in keys if k], context)
            own: set[tuple] = set()
            if parent.name == info.name and all(c in position for c in link.target_columns):
                own = {
                    tuple(db.canonical(v) for v in k) for k in key_values(link.target_columns) if k
                }
            for at, item in enumerate(keys):
                key = item and tuple(db.canonical(v) for v in item)
                if key and at not in skipped and not found.get(key) and key not in own:
                    reject(
                        at,
                        ", ".join(source_of[c] for c in link.columns),
                        "Referência inexistente",
                        f"Não há correspondente em “{link.table}”",
                        _show(item),
                    )

    valid = [at for at in range(len(rows)) if row_ids[at] not in bad and at not in skipped]
    inserts = [at for at in valid if at not in updates]
    simulation = Simulation(
        destination=db.description,
        schema=plan.schema,
        table=plan.table,
        mode=plan.mode,
        total=len(rows),
        inserts=inserts,
        updates=[at for at in valid if at in updates],
        ignored=[at for at in ignored if row_ids[at] not in bad],
        rejected=[at for at in range(len(rows)) if row_ids[at] in bad],
        issues=make_issues(problems),
        blockers=blockers,
        warnings=[],
        operations=[],
        conversions=[],
        rows=rows,
        info=info,
    )
    _describe(db, df, plan, existing, simulation)
    context.progress(4, 4, "Simulação concluída")
    return simulation


def _show(key: tuple) -> Any:
    return key[0] if len(key) == 1 else " | ".join(str(v) for v in key)


def _describe(
    db: Database,
    df: pd.DataFrame,
    plan: MigrationPlan,
    existing: TableInfo | None,
    simulation: Simulation,
) -> None:
    info, warnings = simulation.info, simulation.warnings
    if plan.mode == "create":
        simulation.operations.append(_create_sql(db, plan))
    if simulation.inserts:
        simulation.operations.append(
            f"{_insert_sql(db, plan)}\n-- {len(simulation.inserts)} registros"
        )
    if simulation.updates:
        targets = [c.target for c in plan.columns if c.target not in plan.key]
        if targets:
            simulation.operations.append(
                f"{_update_sql(db, plan, targets)}\n-- {len(simulation.updates)} registros"
            )
    for item in plan.columns:
        column = info.column(item.target)
        simulation.conversions.append(
            f"{item.source} → {item.target} → {column.declared or 'sem tipo'}"
        )
        if column.type.logical == "other":
            warnings.append(
                f"“{item.target}” tem tipo {column.declared or 'não declarado'}: a "
                "compatibilidade só é confirmada na gravação."
            )
    if simulation.ignored:
        warnings.append(
            f"{len(simulation.ignored)} registros não existem no destino e serão "
            "ignorados na atualização."
        )
    if simulation.updates and not plan.keep_when_null:
        warnings.append("Valores nulos da origem vão apagar os valores existentes no destino.")
    if existing:
        if existing.triggers:
            warnings.append(
                "A tabela tem gatilhos cujo efeito não pode ser previsto: "
                + ", ".join(existing.triggers)
            )
        if existing.has_checks:
            warnings.append("A tabela tem restrições CHECK, avaliadas só na gravação.")
        if plan.mode == "insert" and not any(
            group and all(any(c.target == name for c in plan.columns) for name in group)
            for group in [existing.primary_key, *existing.uniques]
        ):
            warnings.append(
                "Nenhuma chave do destino foi mapeada: repetir esta migração vai "
                "inserir os mesmos registros de novo."
            )
    if not plan.atomic:
        warnings.append(
            f"Execução por lotes de {plan.batch_size}: lotes já confirmados não são "
            "desfeitos se um posterior falhar."
        )
    warnings.append(
        "Alterações feitas por outros programas entre a simulação e a execução podem "
        "mudar o resultado; as verificações são refeitas ao executar."
    )


def _verify(
    db: Database,
    plan: MigrationPlan,
    simulation: Simulation,
    batch: list[int],
    context: TaskContext,
) -> None:
    """Relê os registros gravados e compara com o que foi enviado."""
    info = simulation.info
    targets = [c.target for c in plan.columns]
    key = plan.key or info.primary_key
    if key and all(name in targets for name in key):
        spots = [targets.index(name) for name in key]
        sent = {
            tuple(db.canonical(simulation.rows[at][i]) for i in spots): at
            for at in batch
            if all(simulation.rows[at][i] is not None for i in spots)
        }
        bound = [tuple(db.bind(simulation.rows[at][i]) for i in spots) for at in sent.values()]
        updated = set(simulation.updates)
        found = 0
        for row in db.fetch_by_key(info, key, bound, targets, context):
            at = sent.get(tuple(db.canonical(row[i]) for i in spots))
            if at is None:
                continue
            found += 1
            for name, stored, expected in zip(targets, row, simulation.rows[at], strict=True):
                if expected is None and at in updated and plan.keep_when_null:
                    continue
                if _differs(db, info.column(name), stored, expected):
                    raise DatabaseError(
                        f"Conferência falhou: “{name}” foi gravado com valor diferente do enviado."
                    )
        if found != len(sent):
            raise DatabaseError(
                f"Conferência falhou: {found} de {len(sent)} registros localizados."
            )
    elif plan.mode == "create" and plan.atomic:
        names = ", ".join(db.quote(t) for t in targets)
        stored = Counter(
            tuple(db.canonical(v) for v in row)
            for row in db.execute(f"SELECT {names} FROM {db.qualified(plan.schema, plan.table)}")
        )
        expected = Counter(tuple(db.canonical(v) for v in simulation.rows[at]) for at in batch)
        if stored != expected:
            raise DatabaseError("Conferência falhou: o conteúdo gravado difere do enviado.")


def _differs(db: Database, column: ColumnInfo, stored: Any, expected: Any) -> bool:
    left, right = db.canonical(stored), db.canonical(expected)
    if column.declared.lower().startswith("character(") and left is not None:
        left = left.rstrip()
        right = right.rstrip() if right else right
    return left != right and column.type.logical != "other"


def execute(
    open_database: Callable[[bool], Database],
    df: pd.DataFrame,
    plan: MigrationPlan,
    context: TaskContext | None = None,
) -> MigrationResult:
    """Executa a migração. ``open_database(read_only)`` abre uma conexão nova.

    Atômica: tudo ou nada. Por lotes: cada lote é conferido e confirmado separadamente.
    """
    context = context or TaskContext()
    started = time.perf_counter()
    db = open_database(False)
    result = MigrationResult(NOT_STARTED)
    created_file = getattr(db, "exists", True) is False
    in_batch_mode = not plan.atomic
    try:
        db.begin()
        simulation = simulate(db, df, plan, context)
        result.issues = simulation.issues
        result.rejected = len(simulation.rejected)
        result.ignored = len(simulation.ignored)
        if not simulation.can_run(plan):
            db.rollback()
            reasons = simulation.blockers or [
                f"{len(simulation.rejected)} registros rejeitados"
                if simulation.rejected
                else "nenhum registro a gravar"
            ]
            result.error = "Nada foi gravado: " + "; ".join(reasons).rstrip(".") + "."
            return result

        before = 0 if plan.mode == "create" else db.count(plan.schema, plan.table)
        if plan.mode == "create":
            db.execute(_create_sql(db, plan))
            simulation.info = db.table_info(plan.schema, plan.table) or simulation.info
        updated_rows = set(simulation.updates)
        order = simulation.inserts + simulation.updates
        size = max(plan.batch_size, 1)
        for start in range(0, len(order), size):
            context.progress(start, len(order), f"{start:n} de {len(order):n} registros gravados")
            batch = order[start : start + size]
            _write_batch(db, plan, simulation, batch, updated_rows)
            inserted = sum(at not in updated_rows for at in batch)
            if in_batch_mode:
                _verify(db, plan, simulation, batch, context)
                db.commit()
                result.confirmed += len(batch)
                if start + size < len(order):
                    db.begin()
            result.inserted += inserted
            result.updated += len(batch) - inserted
        if plan.atomic:
            context.progress(len(order), len(order), "Conferindo os registros gravados")
            _verify(db, plan, simulation, order, context)
            after = db.count(plan.schema, plan.table)
            if after != before + result.inserted:
                raise DatabaseError(
                    f"Conferência falhou: o destino tem {after} registros; "
                    f"esperados {before + result.inserted}."
                )
            context.check()
            db.commit()
            result.confirmed = len(order)
        result.state = COMMITTED
    except (DatabaseError, CancelledError) as error:
        _undo(db, result, error)
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
        result.duration = time.perf_counter() - started
        if created_file and result.confirmed == 0:
            # Arquivo criado por esta execução e sem nenhum dado confirmado.
            db.path.unlink(missing_ok=True)
    if result.state == COMMITTED:
        _confirm(open_database, plan, before + result.inserted, result)
    return result


def _undo(db: Database, result: MigrationResult, error: Exception) -> None:
    cancelled = isinstance(error, CancelledError)
    result.error = "Migração cancelada." if cancelled else str(error)
    try:
        db.rollback()
    except DatabaseError as failure:
        result.error += f" O ROLLBACK também falhou ({failure}); confira o destino."
    if result.confirmed:
        result.state = PARTIAL
        result.notes.append(
            f"{result.confirmed} registros de lotes anteriores permanecem gravados."
        )
    else:
        result.state = ROLLED_BACK
        result.inserted = result.updated = 0


def _confirm(
    open_database: Callable[[bool], Database],
    plan: MigrationPlan,
    expected: int,
    result: MigrationResult,
) -> None:
    """Conta de novo por outra conexão, que só enxerga o que foi confirmado."""
    try:
        check = open_database(True)
        try:
            result.destination_count = check.count(plan.schema, plan.table)
        finally:
            check.close()
    except DatabaseError as error:
        result.notes.append(f"Gravado, mas a contagem final não pôde ser lida: {error}")
        return
    if result.destination_count != expected:
        result.notes.append(
            f"O destino tem {result.destination_count} registros; esperados "
            f"{expected}. Outro programa pode ter alterado a tabela."
        )


def _write_batch(
    db: Database,
    plan: MigrationPlan,
    simulation: Simulation,
    batch: list[int],
    updated_rows: set[int],
) -> None:
    inserts = [
        tuple(db.bind(v) for v in simulation.rows[at]) for at in batch if at not in updated_rows
    ]
    if inserts:
        db.execute_many(_insert_sql(db, plan), inserts)
    targets = [c.target for c in plan.columns]
    changed = [i for i, name in enumerate(targets) if name not in plan.key]
    updates = [at for at in batch if at in updated_rows]
    if updates and changed:
        keys = [targets.index(name) for name in plan.key]
        db.execute_many(
            _update_sql(db, plan, [targets[i] for i in changed]),
            [tuple(db.bind(simulation.rows[at][i]) for i in changed + keys) for at in updates],
        )
