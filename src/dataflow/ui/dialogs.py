"""Confirmações e janelas de ajuda."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QMessageBox,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from .theme import RESOURCES
from .widgets import button, fit_to_screen, label, message_box, scrollable


def ask(parent: QWidget, title: str, text: str, action: str, details: str = "") -> bool:
    """Confirmação cujo botão diz o que será feito. Cancelar é o padrão."""
    box = message_box(parent, title, text, alert=False)
    box.setTextFormat(Qt.TextFormat.PlainText)
    if details:
        box.setInformativeText(details)
    confirm = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
    cancel = box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    return box.clickedButton() is confirm


def ask_save(parent: QWidget) -> str:
    """O que fazer com alterações não salvas: ``save``, ``discard`` ou ``cancel``."""
    box = message_box(
        parent,
        "Projeto não salvo",
        "Salvar as etapas e bases abertas num projeto?",
        alert=False,
    )
    box.setInformativeText("Os arquivos de origem não foram alterados.")
    save = box.addButton("Salvar projeto", QMessageBox.ButtonRole.AcceptRole)
    discard = box.addButton("Não salvar", QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(save)
    box.setEscapeButton(cancel)
    box.exec()
    clicked = box.clickedButton()
    return "save" if clicked is save else "discard" if clicked is discard else "cancel"


def _closing_row(dialog: QDialog) -> QHBoxLayout:
    row = QHBoxLayout()
    row.addStretch()
    row.addWidget(button("Fechar", dialog.accept))
    return row


class GuideDialog(QDialog):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Documentação")
        viewer = QTextBrowser()
        viewer.setOpenLinks(False)
        viewer.setMarkdown((RESOURCES / "guide.md").read_text(encoding="utf-8"))
        layout = QVBoxLayout(self)
        layout.addWidget(viewer)
        layout.addLayout(_closing_row(self))
        fit_to_screen(self, 760, 620)


class ShortcutsDialog(QDialog):
    """Lista montada a partir das próprias ações, para nunca ficar desatualizada."""

    def __init__(self, actions: list[QAction], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Atalhos")
        body = QWidget()
        grid = QGridLayout(body)
        grid.setHorizontalSpacing(28)
        grid.setVerticalSpacing(6)
        for row, action in enumerate(actions):
            grid.addWidget(label(action.text().replace("&", "").rstrip("…")), row, 0)
            keys = " ou ".join(s.toString() for s in action.shortcuts())
            grid.addWidget(label(keys, "muted"), row, 1)
        grid.setRowStretch(len(actions), 1)
        layout = QVBoxLayout(self)
        layout.addWidget(scrollable(body))
        layout.addLayout(_closing_row(self))
        fit_to_screen(self, 440, 540)


class AboutDialog(QDialog):
    def __init__(self, icon: QIcon, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sobre o DataFlow")
        picture = label()
        picture.setPixmap(icon.pixmap(48, 48))
        text = QVBoxLayout()
        text.addWidget(label("DataFlow", "title"))
        text.addWidget(label(f"Versão {__version__}", "muted"))
        text.addWidget(
            label(
                "Importa, analisa, trata, compara e migra bases de dados neste "
                "computador, sem alterar os arquivos de origem.",
                wrap=True,
            )
        )
        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(picture, 0, Qt.AlignmentFlag.AlignTop)
        text.addStretch()
        top.addLayout(text, 1)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addLayout(_closing_row(self))
        self.setMinimumWidth(420)


def confirm_replace(parent: QWidget, path: Path) -> bool:
    return ask(
        parent,
        "Substituir arquivo",
        f"“{path.name}” já existe e será substituído por esta exportação.",
        "Substituir",
    )
