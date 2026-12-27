# Gera dist/DataFlow/DataFlow.exe:
#     uv run pyinstaller packaging/dataflow.spec --noconfirm
import tomllib
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

root = Path(SPECPATH).parent
resources = root / "src" / "dataflow" / "resources"
version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
numbers = tuple(int(part) for part in version.split(".")) + (0,)

analysis = Analysis(
    [str(root / "packaging" / "launcher.py")],
    pathex=[str(root / "src")],
    datas=[(str(resources), "dataflow/resources")],
    # Carregados em tempo de execução: driver do PostgreSQL e desenho dos ícones em SVG.
    hiddenimports=["psycopg_binary._psycopg", "psycopg_binary.pq", "PySide6.QtSvg"],
    excludes=["tkinter", "pytest", "matplotlib", "scipy", "pyarrow", "IPython", "lxml", "PIL"],
)
archive = PYZ(analysis.pure)
executable = EXE(
    archive,
    analysis.scripts,
    exclude_binaries=True,
    name="DataFlow",
    icon=str(resources / "dataflow.ico"),
    console=False,
    upx=False,
    version=VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            StringFileInfo(
                [
                    StringTable(
                        "041604B0",
                        [
                            StringStruct("FileDescription", "DataFlow"),
                            StringStruct("FileVersion", version),
                            StringStruct("ProductName", "DataFlow"),
                            StringStruct("ProductVersion", version),
                            StringStruct("OriginalFilename", "DataFlow.exe"),
                        ],
                    )
                ]
            ),
            VarFileInfo([VarStruct("Translation", [0x0416, 0x04B0])]),
        ],
    ),
)
COLLECT(executable, analysis.binaries, analysis.datas, name="DataFlow", upx=False)
