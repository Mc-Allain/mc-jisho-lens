"""Enter the DeepL key (first launch, or Settings). It goes to Windows Credential Manager,
never to the settings file."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class DeepLKeyDialog(QDialog):
    """Save stores the key; Skip (first launch) / Cancel leaves things as they are."""

    def __init__(self, key_store, parent: QWidget | None = None, first: bool = False) -> None:
        super().__init__(parent)
        self.keys = key_store
        self.saved = False
        self.setWindowTitle("DeepL key")
        layout = QVBoxLayout(self)
        intro = QLabel(
            ("Jisho Lens can translate each capture to English with DeepL. "
             if first else "")
            + "Paste your DeepL API key (a free key ends in <b>:fx</b>). It is kept in "
            "Windows Credential Manager on this computer and sent only to DeepL. "
            "Get a free key at <a href='https://www.deepl.com/pro-api'>deepl.com/pro-api</a>."
            + ("<br><br>You can skip this and add a key later in Settings; everything else "
               "works without it." if first else ""))
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        intro.setOpenExternalLinks(True)
        intro.setMinimumWidth(420)
        layout.addWidget(intro)
        self.input = QLineEdit()
        self.input.setEchoMode(QLineEdit.EchoMode.Password)
        self.input.setPlaceholderText("DeepL API key")
        layout.addWidget(self.input)
        self.show_key = QCheckBox("Show the key")
        self.show_key.toggled.connect(lambda on: self.input.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        layout.addWidget(self.show_key)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.save_btn = QPushButton("Save")
        self.save_btn.setEnabled(False)
        self.save_btn.setDefault(True)
        self.skip_btn = QPushButton("Skip" if first else "Cancel")
        buttons.addWidget(self.save_btn)
        buttons.addWidget(self.skip_btn)
        layout.addLayout(buttons)
        self.input.textChanged.connect(
            lambda text: self.save_btn.setEnabled(bool(text.strip())))
        self.save_btn.clicked.connect(lambda _checked=False: self._save())
        self.skip_btn.clicked.connect(lambda _checked=False: self.reject())

    def _save(self) -> None:
        key = "".join(self.input.text().split())  # pasted with spaces or a line break
        if not key:
            return
        try:
            self.keys.set(key)
        except OSError as exc:
            QMessageBox.warning(self, "DeepL key", f"The key couldn't be saved: {exc}")
            return
        self.saved = True
        self.accept()
