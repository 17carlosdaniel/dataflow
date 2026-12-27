"""Peças pequenas usadas em mais de uma tela."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from functools import partial
from html import escape

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation, QSize, Qt, QTimer
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .icons import icon, pixmap
from .preferences import Preferences
from .theme import MUTED, PADDING, WARNING


def label(text: str = "", role: str | None = None, wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    return widget


def set_role(widget: QWidget, role: str) -> None:
    widget.setProperty("role", role)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def set_primary(widget: QPushButton, primary: bool) -> None:
    """Só o próximo passo da tela fica em destaque."""
    set_role(widget, "primary" if primary else "")


def set_figures(widget: QLabel, parts: Iterable[str], notes: Iterable[str] = ()) -> None:
    """Contagens com o número em destaque; cada uma só quebra de linha inteira."""
    shown = [
        re.sub(r"^[\d.]+|(?<=: )[\d.]+", r"<b>\g<0></b>", escape(part)).replace(" ", "&nbsp;")
        for part in parts
    ]
    lines = ["&nbsp;&nbsp;&nbsp;&nbsp; ".join(shown), *map(escape, notes)]
    widget.setTextFormat(Qt.TextFormat.RichText)
    widget.setText("<br>".join(lines))


def panel(content: QWidget) -> QWidget:
    """Área de conteúdo: o fundo próprio a separa das vizinhas, sem linhas."""
    content.setObjectName("panel")
    content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    return content


def button(
    text: str, action: Callable[[], object], primary: bool = False, icon_name: str | None = None
) -> QPushButton:
    widget = QPushButton(text)
    if primary:
        widget.setProperty("role", "primary")
    if icon_name:
        widget.setIcon(icon(icon_name, on_primary=primary))
        # O Qt encosta o ícone no texto e não oferece ajuste dessa distância.
        widget.setText(f" {text}")
        widget.setAccessibleName(text)
    widget.clicked.connect(lambda: action())
    return widget


def tool_button(icon_name: str, tip: str, action: Callable[[], object]) -> QToolButton:
    widget = QToolButton()
    widget.setIcon(icon(icon_name))
    widget.setToolTip(tip)
    widget.setAccessibleName(tip)
    widget.clicked.connect(lambda: action())
    return widget


def message_box(parent: QWidget | None, title: str, text: str, alert: bool) -> QMessageBox:
    """Caixa de mensagem com ícone do próprio conjunto, no lugar do ícone do sistema."""
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(text)
    box.setIconPixmap(pixmap("alert" if alert else "question", WARNING if alert else MUTED, 32))
    return box


class Combo(QComboBox):
    """A roda do mouse rola o painel em vez de trocar a opção sem querer."""

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


class Spin(QSpinBox):
    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


def refit_tabs(tabs: QTabWidget) -> None:
    """Se os textos mudam com as abas fora da tela, o Qt mantém a largura antiga e os corta."""
    tabs.tabBar().setIconSize(tabs.tabBar().iconSize())


def fit_to_screen(window: QWidget, width: int, height: int) -> None:
    """Tamanho inicial que cabe na tela mesmo com escala de 200%."""
    area = window.screen().availableGeometry()
    window.resize(min(width, area.width() - 40), min(height, area.height() - 60))


def combo(items: dict[str, str] | Iterable[str], current: str | None = None) -> QComboBox:
    """Os itens guardam a chave em ``currentData``."""
    widget = Combo()
    widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    widget.setMinimumContentsLength(8)
    pairs = items.items() if isinstance(items, dict) else ((item, item) for item in items)
    for key, text in pairs:
        widget.addItem(text, key)
    if current is not None:
        widget.setCurrentIndex(widget.findData(current))
    return widget


class VerticalArea(QScrollArea):
    """Rola só na vertical: a largura mínima é a do conteúdo, para nada ficar cortado."""

    def minimumSizeHint(self) -> QSize:
        width = self.widget().minimumSizeHint().width() if self.widget() else 0
        return QSize(width + self.verticalScrollBar().sizeHint().width(), 60)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:
            self.updateGeometry()
        return super().eventFilter(watched, event)


def scrollable(content: QWidget, as_panel: bool = False) -> QScrollArea:
    content.setObjectName("scrollBody")
    area = VerticalArea()
    if as_panel:
        panel(area)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(content)
    area.setFrameShape(QFrame.Shape.NoFrame)
    return area


def form_with_action(content: QWidget, *footer: QWidget) -> QWidget:
    """Formulário que rola, com o passo principal sempre à vista embaixo."""
    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    layout.addWidget(scrollable(content), 1)
    for widget in footer:
        layout.addWidget(widget)
    return holder


def check_item(checked: bool, tip: str) -> QTableWidgetItem:
    item = QTableWidgetItem()
    item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
    item.setToolTip(tip)
    return item


def text_item(text: str) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
    item.setToolTip(text)
    return item


def mapping_table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(34)
    table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    table.setShowGrid(False)
    table.horizontalHeader().setHighlightSections(False)
    table.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    return table


class ColumnPicker(QWidget):
    """Lista de colunas com caixas de seleção."""

    def __init__(
        self, names: Iterable[str], checked: Iterable[str] = (), movable: bool = False
    ) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.list = QListWidget()
        self.list.setMinimumHeight(110)
        if movable:
            self.list.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        chosen = set(checked)
        for name in names:
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if name in chosen else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        links = QHBoxLayout()
        for text, mark in (("Todas", True), ("Nenhuma", False)):
            link = button(text, partial(self._set_all, mark))
            link.setProperty("role", "quiet")
            links.addWidget(link)
        links.addStretch()
        layout.addWidget(self.list, 1)
        layout.addLayout(links)

    def _set_all(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(state)

    @property
    def selected(self) -> list[str]:
        items = (self.list.item(i) for i in range(self.list.count()))
        return [i.text() for i in items if i.checkState() == Qt.CheckState.Checked]


class Notice(QFrame):
    """Confirmação curta no rodapé da área de trabalho. Some sozinha; não interrompe."""

    # Curva e duração curtas: confirma a ação sem atrasar o próximo passo.
    _FADE_MS = 160
    _VISIBLE_MS = 6000

    def __init__(self, host: QWidget, preferences: Preferences) -> None:
        super().__init__(host)
        self.setObjectName("notice")
        self._host = host
        self._preferences = preferences
        self._text = label(wrap=True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(PADDING, 7, 6, 7)
        layout.addWidget(self._text, 1)
        layout.addWidget(tool_button("close", "Fechar aviso", self.hide))
        self._effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._effect)
        self._fade = QPropertyAnimation(self._effect, b"opacity", self)
        self._fade.setDuration(self._FADE_MS)
        self._fade.setEasingCurve(QEasingCurve.Type.OutQuint)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        host.installEventFilter(self)
        self.hide()

    def show_message(self, text: str, role: str = "success") -> None:
        self._text.setText(text)
        set_role(self._text, role)
        self._place()
        self.show()
        self.raise_()
        self._fade.stop()
        if self._preferences.animations:
            self._fade.setStartValue(0.0)
            self._fade.setEndValue(1.0)
            self._fade.start()
        else:
            self._effect.setOpacity(1.0)
        self._timer.start(self._VISIBLE_MS)

    def _place(self) -> None:
        width = min(560, self._host.width() - 24)
        self.setFixedWidth(max(width, 200))
        self.adjustSize()
        self.move(
            (self._host.width() - self.width()) // 2, self._host.height() - self.height() - 14
        )

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Resize and self.isVisible():
            self._place()
        return False
