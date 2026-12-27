"""Ícones lineares próprios, desenhados numa grade de 24 unidades."""

from __future__ import annotations

from functools import cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .theme import CONTROL, MUTED, ON_PRIMARY, TEXT

_SHAPES = {
    "new": '<path d="M13 3H6v18h12V8zM13 3v5h5M12 11.5v6M9 14.5h6"/>',
    "folder": '<path d="M3 6h6l2 2.5h10V19H3z"/>',
    "save": '<path d="M4 4h13l3 3v13H4zM8 4v5h7V4M8 20v-6h8v6"/>',
    "import": '<path d="M12 3v11M8 10l4 4 4-4M4 15v5h16v-5"/>',
    "export": '<path d="M12 14V3M8 7l4-4 4 4M4 15v5h16v-5"/>',
    "undo": '<path d="M8 5L4 9l4 4M4 9h10a5.5 5.5 0 0 1 0 11h-4"/>',
    "redo": '<path d="M16 5l4 4-4 4M20 9H10a5.5 5.5 0 0 0 0 11h4"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5.5 5.5"/>',
    "table": '<path d="M3.5 5h17v14h-17zM3.5 10h17M3.5 14.5h17M9.5 5v14"/>',
    "quality": '<path d="M4 4h11v8M4 4v16h8M7.5 8.5h4M7.5 12h3"/><path d="M13 17l3 3 5-6"/>',
    "transform": '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/>'
    '<circle cx="9" cy="17" r="2"/>',
    "compare": '<path d="M3.5 5h7v14h-7zM13.5 5h7v14h-7zM5.5 9h3M5.5 12h3M15.5 9h3M15.5 15h3"/>',
    "database": '<ellipse cx="12" cy="6" rx="7.5" ry="3"/>'
    '<path d="M4.5 6v12c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3V6M4.5 12c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3"/>',
    "report": '<path d="M6 3h12v18H6zM9 8h6M9 12h6M9 16h3"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 '
    '2.1M16.3 16.3l2.1 2.1M18.4 5.6l-2.1 2.1M7.7 16.3l-2.1 2.1"/>',
    "edit": '<path d="M4 20l1-4.5L16 4.5l3.5 3.5L8.5 19zM13.5 7l3.5 3.5"/>',
    "remove": '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5.5M14 11v5.5"/>',
    "copy": '<path d="M8 8h12v12H8zM16 8V4H4v12h4"/>',
    "duplicate": '<path d="M4 6h16v5H4zM4 14h16v5H4z"/>',
    "question": '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.6 2.2c-.8.4-1.1.9-1.1 1.8'
    'M12 16.8v.2"/>',
    "alert": '<path d="M12 4l9 16H3zM12 10v4.5M12 17v.2"/>',
    "filter": '<path d="M3.5 5h17l-6.5 8v6l-4 1.5V13z"/>',
    "close": '<path d="M6 6l12 12M18 6L6 18"/>',
    "collapse": '<path d="M4 5h16v14H4zM9.5 5v14M16 9.5L13.5 12l2.5 2.5"/>',
    "expand": '<path d="M4 5h16v14H4zM9.5 5v14M13.5 9.5L16 12l-2.5 2.5"/>',
    "columns": '<path d="M4 5h4v14H4zM10 5h4v14h-4zM16 5h4v14h-4z"/>',
    "toggle": '<path d="M8 7h8a5 5 0 0 1 0 10H8A5 5 0 0 1 8 7z"/><circle cx="16" cy="12" r="2"/>',
}


def pixmap(name: str, color: str, size: int = 18, ratio: float = 3.0) -> QPixmap:
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
        f'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">{_SHAPES[name]}</svg>'
    )
    image = QPixmap(int(size * ratio), int(size * ratio))
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    QSvgRenderer(QByteArray(svg.encode())).render(painter, QRectF(image.rect()))
    painter.end()
    image.setDevicePixelRatio(ratio)
    return image


@cache
def icon(name: str, on_primary: bool = False) -> QIcon:
    if on_primary:
        return QIcon(pixmap(name, ON_PRIMARY))
    result = QIcon(pixmap(name, MUTED))
    result.addPixmap(pixmap(name, TEXT), QIcon.Mode.Active)
    result.addPixmap(pixmap(name, TEXT), QIcon.Mode.Normal, QIcon.State.On)
    result.addPixmap(pixmap(name, CONTROL), QIcon.Mode.Disabled)
    return result
