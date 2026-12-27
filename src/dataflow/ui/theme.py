"""Cores, tipografia e folha de estilo. Nenhum outro módulo define cores."""

from __future__ import annotations

from functools import cache
from pathlib import Path

from PySide6.QtCore import QDir
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

RESOURCES = Path(__file__).parent.parent / "resources"

# Neutros: a janela é o tom mais escuro e cada área de conteúdo fica um degrau acima.
BACKGROUND = "#101318"
SURFACE = "#1A1F27"
STRIPE = "#1E242D"
FIELD = "#202631"
ELEVATED = "#262D38"
BORDER = "#343D49"
CONTROL = "#6E7988"
TEXT = "#E8EDF3"
MUTED = "#A6B1C0"

# As quatro cores com significado: azul age ou seleciona, turquesa indica valor alterado ou
# concluído, âmbar avisa e vermelho é só para erro.
PRIMARY = "#3B82F6"
ACCENT = "#2DD4BF"
WARNING = "#FBBF24"
ERROR = "#F87171"

PRIMARY_HOVER = "#5B98F8"
# Branco sobre PRIMARY fica em 3,7:1; o texto escuro passa de 4,5:1.
ON_PRIMARY = "#0A0F18"
SELECTION = "#24406B"
ERROR_TINT = "#33222A"
WARNING_TINT = "#2F2A1F"

SEVERITY_COLORS = {"erro": ERROR, "aviso": WARNING, "info": MUTED}

# Distância entre áreas e margem interna delas. Dentro de uma área, os itens ficam a 6 ou 8.
GAP = 10
PADDING = 12


@cache
def color(value: str) -> QColor:
    return QColor(value)


def _family(*candidates: str) -> str:
    available = set(QFontDatabase.families())
    return next((name for name in candidates if name in available), QFont().defaultFamily())


def ui_font() -> QFont:
    font = QFont(_family("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI"))
    font.setPointSizeF(9.5)
    return font


def mono_font() -> QFont:
    font = QFont(_family("Cascadia Mono", "Consolas", "Courier New"))
    font.setPointSizeF(9.5)
    return font


def _stylesheet() -> str:
    return f"""
* {{ outline: none; }}
QWidget {{ color: {TEXT}; }}
QMainWindow, QDialog, QStackedWidget {{ background: {BACKGROUND}; }}
QToolTip {{ background: {ELEVATED}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px 6px; }}

#panel, #navigation, QTabWidget::pane {{ background: {SURFACE}; border: none; border-radius: 8px; }}
QTabWidget::pane {{ padding: 8px; }}
#scrollBody, #plain, QTabWidget QStackedWidget {{ background: transparent; }}
QAbstractScrollArea::corner {{ background: transparent; border: none; }}

QMenuBar {{ background: {BACKGROUND}; border: none; padding: 2px 0; }}
QMenuBar::item {{ padding: 4px 9px; border-radius: 4px; background: transparent; }}
QMenuBar::item:selected {{ background: {ELEVATED}; }}
QMenu {{ background: {ELEVATED}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 5px 28px 5px 12px; border-radius: 4px; }}
QMenu::item:selected {{ background: {SELECTION}; }}
QMenu::item:disabled {{ color: {CONTROL}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
QMenu::icon {{ padding-left: 8px; }}

QToolBar {{ background: {BACKGROUND}; border: none; padding: 2px 0 8px 0; spacing: 2px; }}
QToolBar::separator {{ width: 24px; background: transparent; }}
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 4px;
    padding: 5px 8px; }}
QToolButton:hover {{ background: {ELEVATED}; }}
QToolButton:pressed, QToolButton:checked {{ background: {SELECTION}; }}
QToolButton:focus {{ border-color: {PRIMARY}; }}
QToolButton:disabled {{ color: {CONTROL}; }}

#navigation QToolButton {{ padding: 6px 8px; color: {MUTED}; text-align: left; }}
#navigation QToolButton:hover {{ color: {TEXT}; }}
#navigation QToolButton:checked {{ color: {TEXT}; }}
#navigation #collapse:checked {{ background: transparent; color: {MUTED}; }}
#navigation #collapse:hover {{ background: {ELEVATED}; color: {TEXT}; }}

QStatusBar {{ background: {BACKGROUND}; border: none; color: {MUTED}; }}
QStatusBar::item {{ border: none; }}
QStatusBar QPushButton {{ min-height: 16px; padding: 2px 9px; }}
QStatusBar QLabel {{ color: {MUTED}; padding: 0 4px; }}
#statusButton, #link {{ background: transparent; border: 1px solid transparent; }}
#link {{ text-align: left; padding: 5px 8px; }}
#statusButton:hover, #link:hover {{ background: {ELEVATED}; }}
#statusButton:focus, #link:focus {{ border-color: {PRIMARY}; }}

QDockWidget {{ color: {MUTED}; titlebar-close-icon: url(icons:close.svg); }}
QDockWidget::title {{ background: transparent; padding: 6px 12px; }}
QDockWidget::close-button {{ border: none; border-radius: 3px; background: transparent; padding: 0; }}
QDockWidget::close-button:hover {{ background: {BORDER}; }}
QMainWindow::separator {{ background: transparent; width: {GAP}px; height: {GAP}px; }}
QMainWindow::separator:hover {{ background: {ELEVATED}; }}
QSplitter::handle {{ background: transparent; border-radius: 4px; }}
QSplitter::handle:horizontal {{ width: {GAP}px; }}
QSplitter::handle:vertical {{ height: {GAP}px; }}
QSplitter::handle:hover {{ background: {ELEVATED}; }}

QLabel[role="title"] {{ font-size: 15pt; font-weight: 600; }}
QLabel[role="heading"] {{ font-size: 11pt; font-weight: 600; }}
QLabel[role="group"] {{ font-size: 8.5pt; color: {MUTED}; padding: 10px 8px 2px 9px; }}
QLabel[role="muted"] {{ color: {MUTED}; }}
QLabel[role="error"] {{ color: {ERROR}; }}
QLabel[role="warning"] {{ color: {WARNING}; }}
QLabel[role="success"] {{ color: {ACCENT}; }}

QPushButton {{ background: {ELEVATED}; border: 1px solid {BORDER}; border-radius: 4px;
    padding: 4px 13px; min-height: 20px; }}
QPushButton:hover {{ background: {BORDER}; }}
QPushButton:pressed {{ background: {FIELD}; }}
QPushButton:focus {{ border-color: {PRIMARY}; }}
QPushButton:disabled {{ color: {CONTROL}; background: transparent; }}
QPushButton[role="primary"] {{ background: {PRIMARY}; border-color: {PRIMARY};
    color: {ON_PRIMARY}; font-weight: 600; }}
QPushButton[role="primary"]:hover {{ background: {PRIMARY_HOVER}; }}
QPushButton[role="primary"]:focus {{ border-color: {TEXT}; }}
QPushButton[role="primary"]:disabled {{ background: transparent; border-color: {BORDER};
    color: {CONTROL}; }}
QPushButton[role="quiet"] {{ background: transparent; border-color: transparent; color: {MUTED};
    padding: 2px 8px; }}
QPushButton[role="quiet"]:hover {{ background: {ELEVATED}; color: {TEXT}; }}
QPushButton[role="quiet"]:focus {{ border-color: {PRIMARY}; }}

QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextBrowser {{ background: {FIELD};
    border: 1px solid {BORDER}; border-radius: 4px; padding: 4px 7px;
    selection-background-color: {SELECTION}; selection-color: {TEXT}; }}
QLineEdit, QComboBox {{ min-height: 20px; }}
QSpinBox {{ min-height: 18px; padding: 3px 7px; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextBrowser:focus {{
    border-color: {PRIMARY}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ color: {CONTROL};
    background: transparent; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox::down-arrow {{ image: url(icons:chevron-down.svg); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {ELEVATED}; border: 1px solid {BORDER};
    selection-background-color: {SELECTION}; padding: 2px; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 16px; border: none; background: transparent; }}
QSpinBox::up-arrow {{ image: url(icons:chevron-up.svg); width: 10px; height: 10px; }}
QSpinBox::down-arrow {{ image: url(icons:chevron-down.svg); width: 10px; height: 10px; }}

QCheckBox, QRadioButton {{ spacing: 7px; }}
QCheckBox::indicator, QListView::indicator, QTableView::indicator {{ width: 14px; height: 14px;
    border: 1px solid {CONTROL}; border-radius: 3px; background: {FIELD}; }}
QCheckBox::indicator:checked, QListView::indicator:checked, QTableView::indicator:checked {{
    background: {PRIMARY}; border-color: {PRIMARY}; image: url(icons:check.svg); }}
QRadioButton::indicator {{ width: 14px; height: 14px; border: 1px solid {CONTROL};
    border-radius: 8px; background: {FIELD}; }}
QRadioButton::indicator:checked {{ width: 6px; height: 6px; border: 5px solid {PRIMARY};
    background: {ON_PRIMARY}; }}
QRadioButton::indicator:disabled {{ border-color: {BORDER}; }}
QRadioButton:disabled {{ color: {CONTROL}; }}
QCheckBox:focus, QRadioButton:focus {{ color: {PRIMARY_HOVER}; }}
QCheckBox::indicator:focus {{ border-color: {TEXT}; }}

QTableView, QListView, QTreeView {{ background: {SURFACE}; alternate-background-color: {STRIPE};
    border: 1px solid transparent; selection-background-color: {SELECTION};
    selection-color: {TEXT}; }}
QTableView:focus, QListView:focus {{ border-color: {BORDER}; }}
QListView {{ background: {FIELD}; border-radius: 4px; }}
QListView#plain {{ background: transparent; }}
QListView::item {{ padding: 3px 4px; }}
QTableView::item {{ padding: 0 4px; border: none; }}
QTableView QLineEdit, QTableView QComboBox {{ margin: 2px 4px; }}
QHeaderView {{ background: {SURFACE}; border: none; }}
QHeaderView::section {{ background: {SURFACE}; color: {MUTED}; border: none; padding: 3px 7px; }}
QHeaderView::section:horizontal {{ border-bottom: 1px solid {BORDER}; }}
QHeaderView::section:hover {{ color: {TEXT}; background: {ELEVATED}; }}
QTableCornerButton::section {{ background: {SURFACE}; border: none;
    border-bottom: 1px solid {BORDER}; }}

QTabBar {{ background: transparent; qproperty-drawBase: 0; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 5px 12px; margin-bottom: 5px;
    min-height: 18px;    border-bottom: 2px solid transparent; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom-color: {PRIMARY}; }}
QTabBar::tab:focus {{ color: {PRIMARY_HOVER}; }}
QTabBar::close-button {{ image: url(icons:close.svg); border-radius: 3px; }}
QTabBar::close-button:hover {{ background: {BORDER}; }}

QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 11px; }}
QScrollBar:horizontal {{ background: transparent; height: 11px; }}
QScrollBar::handle {{ background: {BORDER}; border-radius: 3px; margin: 2px; min-height: 28px;
    min-width: 28px; }}
QScrollBar::handle:hover {{ background: {CONTROL}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QProgressBar {{ background: {FIELD}; border: none; border-radius: 3px; text-align: center; }}
QProgressBar::chunk {{ background: {PRIMARY}; border-radius: 3px; }}
#notice {{ background: {ELEVATED}; border: 1px solid {BORDER}; border-radius: 6px; }}
#dropArea {{ border: 1px dashed {CONTROL}; border-radius: 8px; background: {SURFACE}; }}
#dropArea[active="true"] {{ border-color: {PRIMARY}; background: {ELEVATED}; }}
"""


def apply_theme(app: QApplication) -> None:
    # O prefixo evita escrever o caminho no CSS: espaço ou acento na pasta invalidava as regras.
    QDir.setSearchPaths("icons", [str(RESOURCES)])
    app.setStyle("Fusion")
    app.setFont(ui_font())
    palette = QPalette()
    roles = QPalette.ColorRole
    for role, color in {
        roles.Window: BACKGROUND,
        roles.WindowText: TEXT,
        roles.Base: SURFACE,
        roles.AlternateBase: STRIPE,
        roles.Text: TEXT,
        roles.Button: ELEVATED,
        roles.ButtonText: TEXT,
        roles.ToolTipBase: ELEVATED,
        roles.ToolTipText: TEXT,
        roles.Highlight: SELECTION,
        roles.HighlightedText: TEXT,
        roles.PlaceholderText: "#8793A3",
        roles.Link: PRIMARY_HOVER,
    }.items():
        palette.setColor(role, QColor(color))
    for role in (roles.Text, roles.WindowText, roles.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(CONTROL))
    app.setPalette(palette)
    app.setStyleSheet(_stylesheet())
