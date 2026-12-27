""" Workspace tab where could see the tests and the rules together"""
    
import pathlib
from PyQt5.QtWidgets import QWidget, QVBoxLayout, QTextBrowser
from PyQt5.QtCore import Qt


class WorkspaceTab(QWidget):
    """
    A QWidget that displays help content loaded from an HTML file.
    (R0903: This is a simple display widget with no public methods
    needed beyond its initialization, which is acceptable for this use case.)
    """
    def __init__(self, parent=None):
        super().__init__(parent)   