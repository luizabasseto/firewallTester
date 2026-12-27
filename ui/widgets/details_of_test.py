"""Modal window that shows every detail of one test, including the (often long) Data field."""
import ast
import json

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (QApplication, QDialog, QFormLayout, QHBoxLayout, QLabel,
                             QPlainTextEdit, QPushButton, QVBoxLayout)

SUMMARY_FIELDS = ["Source", "Destination", "Protocol", "Src Port", "Dst Port",
                  "Expected", "Result", "Flow"]
RESULT_COLORS = {"Pass": "#146C3F", "Fail": "#A3221A", "ERROR": "#7A4B00"}


def format_data(raw):
    """Turns the Data text (a Python dict printed as text) into readable, indented JSON."""
    if not raw.strip():
        return "No data yet. Run this test to see the details."
    try:
        data = ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        return raw
    if isinstance(data, dict):
        return json.dumps(data, indent=2, ensure_ascii=False, default=str)
    return raw


class TestDetailDialog(QDialog):
    """Read-only window with the values of one row of the tests table."""

    def __init__(self, values, parent=None):
        """values: dict {column name: text} of the selected test."""
        super().__init__(parent)
        self.setWindowTitle(f"Test {values.get('#', '')} details")
        self.setModal(True)
        self.setMinimumSize(640, 460)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        for name in SUMMARY_FIELDS:
            text = values.get(name, "") or "-"
            label = QLabel(text)
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            if name == "Result" and text in RESULT_COLORS:
                label.setStyleSheet(f"font-weight: bold; color: {RESULT_COLORS[text]};")
            form.addRow(f"{name}:", label)
        layout.addLayout(form)

        layout.addWidget(QLabel("Data:"))
        self.data_view = QPlainTextEdit()
        self.data_view.setReadOnly(True)
        self.data_view.setFont(QFont("Monospace", 10))
        self.data_view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.data_view.setPlainText(format_data(values.get("Data", "")))
        layout.addWidget(self.data_view, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_copy = QPushButton("Copy data")
        btn_copy.clicked.connect(
            lambda: QApplication.clipboard().setText(self.data_view.toPlainText()))
        btn_close = QPushButton("Close")
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.accept)
        buttons.addWidget(btn_copy)
        buttons.addWidget(btn_close)
        layout.addLayout(buttons)


def show_test_details(parent, item, header_labels):
    """Opens the details window for one QTreeWidgetItem of the tests table."""
    values = {name: item.text(i) for i, name in enumerate(header_labels)}
    TestDetailDialog(values, parent).exec_()