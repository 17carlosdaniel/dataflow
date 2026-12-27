"""Mede tempo, memória e resposta da interface com bases sintéticas.

    python examples/medir_desempenho.py                1 mil, 10 mil e 100 mil registros
    python examples/medir_desempenho.py 1000000        outro tamanho

Núcleo e interface rodam em processos próprios, em pasta temporária apagada no fim. O XLSX só é
medido até 100 mil registros, por ser lento. "Maior pausa" é o
maior intervalo em que a interface deixou de atender eventos durante a tarefa.
"""

import csv
import ctypes
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Any


class _MemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        *[
            (name, ctypes.c_size_t)
            for name in (
                "PeakWorkingSetSize",
                "WorkingSetSize",
                "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage",
                "QuotaNonPagedPoolUsage",
                "PagefileUsage",
                "PeakPagefileUsage",
            )
        ],
    ]


def memory_mb() -> tuple[int, int]:
    """Memória do processo agora e no pico, em MB."""
    counters = _MemoryCounters(cb=ctypes.sizeof(_MemoryCounters))
    query = ctypes.windll.psapi.GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MemoryCounters), wintypes.DWORD]
    ctypes.windll.kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    query(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
    return counters.WorkingSetSize >> 20, counters.PeakWorkingSetSize >> 20


def show(name: str, seconds: float, extra: str = "") -> None:
    print(f"  {name:<34}{seconds:>8.2f} s   {memory_mb()[0]:>5} MB   {extra}", flush=True)


def timed(name: str, action: Callable[[], Any]) -> Any:
    start = time.perf_counter()
    result = action()
    show(name, time.perf_counter() - start)
    return result


def measure_core(source: Path, folder: Path) -> None:
    from dataflow.core.compare import CompareOptions, compare
    from dataflow.core.pipeline import Pipeline, build_preview, make_step
    from dataflow.core.quality import analyze
    from dataflow.core.selection import select_rows
    from dataflow.database.migration import ColumnMap, MigrationPlan, execute, simulate
    from dataflow.database.schema import suggest_type
    from dataflow.database.sqlite import SqliteDatabase
    from dataflow.io.files import initial_source, read_file
    from dataflow.io.writers import ExportOptions, export_table

    data = timed("Importar CSV", lambda: read_file(initial_source(source)))
    pipeline = Pipeline(data.df)
    timed("Analisar qualidade", lambda: analyze(data.df))
    for name, step in (
        ("Prévia: padronizar telefones", make_step("normalize_phone", columns=["telefone"])),
        ("Prévia: padronizar datas", make_step("convert_dates", columns=["cadastro"], order="dmy")),
        ("Prévia: converter números", make_step("convert_numbers", columns=["valor"], style="br")),
    ):
        steps = pipeline.with_step(step)
        pipeline.commit(
            timed(name, lambda s=steps, u=step.uid: build_preview(pipeline, s, u)).steps
        )
    df = pipeline.run().df
    timed("Pesquisar em todas as colunas", lambda: select_rows(df, "silva"))
    timed("Ordenar por valor", lambda: select_rows(df, sort_column="valor"))
    fields = [(n, n) for n in ("nome", "cidade", "status")]
    timed(
        "Comparar com a base original",
        lambda: compare(data.df, df, [("codigo", "codigo")], fields, CompareOptions()),
    )
    for suffix in ("csv", "xlsx") if len(df) <= 100_000 else ("csv",):
        timed(
            f"Exportar {suffix.upper()}",
            lambda s=suffix: export_table(df, folder / f"saida.{s}", ExportOptions()),
        )
    maps = [ColumnMap(c, c, suggest_type(df[c])) for c in df.columns]
    plan = MigrationPlan("", "clientes", "create", maps, key=["codigo"])
    target = folder / "destino.db"
    database = SqliteDatabase(target)
    timed("Simular migração (SQLite)", lambda: simulate(database, df, plan))
    database.close()
    result = timed(
        "Migrar e conferir (SQLite)",
        lambda: execute(lambda read_only: SqliteDatabase(target, read_only), df, plan),
    )
    assert result.destination_count == len(df)


def measure_interface(source: Path, folder: Path) -> None:
    from PySide6.QtCore import QEventLoop, QSettings, Qt, QTimer

    from dataflow.__main__ import create_app
    from dataflow.core.pipeline import make_step
    from dataflow.ui.import_dialog import ImportDialog
    from dataflow.ui.main_window import MainWindow

    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(folder / "cfg"))
    create_app(["medir"])
    window = MainWindow()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.show()

    def wait(name: str) -> None:
        loop, ticks = QEventLoop(), [time.perf_counter()]
        timer = QTimer()

        def tick() -> None:
            ticks.append(time.perf_counter())
            if not window.runner.busy:
                loop.quit()

        timer.timeout.connect(tick)
        timer.start(5)
        loop.exec()
        longest = max(b - a for a, b in zip(ticks, ticks[1:], strict=False))
        show(name, ticks[-1] - ticks[0], f"maior pausa {longest * 1000:.0f} ms")

    window.open_paths([source])
    wait("Interface: identificar arquivo")
    dialog = window.findChild(ImportDialog)
    wait("Interface: prévia da importação")
    dialog.start_import()
    wait("Interface: importar e exibir")
    step = make_step("normalize_phone", columns=["telefone"])
    steps = window.session.current.dataset.pipeline.with_step(step)
    window.session.preview(steps, step.uid, window.session.commit)
    wait("Interface: transformar e exibir")
    window.data.search.setText("silva")
    pause = QEventLoop()
    QTimer.singleShot(320, pause.quit)
    pause.exec()
    wait("Interface: pesquisar")
    window.session.modified = False
    window.close()
    # Sem isto, as preferências seriam gravadas ao sair e recriariam a pasta temporária.
    QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, "DataFlow", "DataFlow").sync()


def measure(part: str, count: int) -> None:
    from gerar_exemplos import HEADER, random, record

    sys.stdout.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        source = folder / "clientes.csv"
        rng = random.Random(1)
        with source.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(HEADER)
            writer.writerows(record(n, rng) for n in range(1, count + 1))
        size = source.stat().st_size / 2**20
        print(f"{part}: {count} registros, {len(HEADER)} colunas, {size:.1f} MB", flush=True)
        (measure_core if part == "nucleo" else measure_interface)(source, folder)
        print(f"  Pico de memória do processo: {memory_mb()[1]} MB", flush=True)


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] in ("nucleo", "interface"):
        measure(sys.argv[1], int(sys.argv[2]))
        return
    for count in sys.argv[1:] or ["1000", "10000", "100000"]:
        for part in ("nucleo", "interface"):
            subprocess.run([sys.executable, __file__, part, count], check=True)


if __name__ == "__main__":
    main()
