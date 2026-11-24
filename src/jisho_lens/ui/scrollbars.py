"""One scrollbar design for the whole app: the Qt widgets (style sheet) and the text
window's page (Chromium CSS) look the same — slim, dark track, rounded handle that lightens
on hover, no arrow buttons."""

from __future__ import annotations

WIDTH = 10  # px
TRACK = "transparent"  # the background of whatever the scrollbar sits in
HANDLE = "#4a5060"
HANDLE_HOVER = "#6b7385"
RADIUS = 4

QSS = f"""
QScrollBar:vertical {{ background: {TRACK}; width: {WIDTH}px; margin: 0; border: none; }}
QScrollBar:horizontal {{ background: {TRACK}; height: {WIDTH}px; margin: 0; border: none; }}
QScrollBar::handle:vertical {{ background: {HANDLE}; min-height: 24px;
    border-radius: {RADIUS}px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {HANDLE}; min-width: 24px;
    border-radius: {RADIUS}px; margin: 2px; }}
QScrollBar::handle:hover {{ background: {HANDLE_HOVER}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none;
    background: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QAbstractScrollArea::corner {{ background: {TRACK}; }}
"""

CSS = f"""
::-webkit-scrollbar {{ width: {WIDTH}px; height: {WIDTH}px; background: {TRACK}; }}
::-webkit-scrollbar-track {{ background: {TRACK}; }}
::-webkit-scrollbar-thumb {{ background: {HANDLE}; border-radius: {RADIUS}px;
    border: 2px solid transparent; background-clip: padding-box; min-height: 24px; }}
::-webkit-scrollbar-thumb:hover {{ background: {HANDLE_HOVER}; }}
::-webkit-scrollbar-button {{ display: none; width: 0; height: 0; }}
::-webkit-scrollbar-corner {{ background: {TRACK}; }}
"""


def apply_to(app) -> None:
    """Every Qt scrollbar in the app gets the design (added to any app style sheet)."""
    current = app.styleSheet() or ""
    if "QScrollBar:vertical" not in current:
        app.setStyleSheet(current + QSS)
