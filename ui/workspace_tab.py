"""Workspace tab: the firewall rules and the firewall tests together, in one resizable view."""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QFrame, QGroupBox, QHBoxLayout, QPushButton, QScrollArea,
                             QSplitter, QVBoxLayout, QWidget)

from .firewall_rules_tab import FirewallRulesTab
from .firewall_tests_tab import FirewallTestsTab


class WorkspaceTab(QWidget):
    """
    A QWidget that shows the firewall rules and the firewall tests side by side.

    It has its own copy of the rules editor and of the tests table, so the original
    'Firewall Rules' and 'Firewall Tests' tabs keep working on their own, as before.
    The two copies do not share their content (rules text, list of tests).
    """

    def __init__(self, container_manager, test_runner, hosts_for_combobox,
                 all_hosts_data, config, parent=None):
        super().__init__(parent)
        self.rules_tab = FirewallRulesTab(container_manager, hosts_for_combobox, config)
        self.tests_tab = FirewallTestsTab(test_runner, all_hosts_data, config, container_manager)

        main_layout = QVBoxLayout(self)

        top_layout = QHBoxLayout()
        top_layout.addStretch(1)
        self.btn_orientation = QPushButton("Stack vertically")
        self.btn_orientation.setToolTip("Switch between side by side and one above the other")
        self.btn_orientation.clicked.connect(self._toggle_orientation)
        top_layout.addWidget(self.btn_orientation)
        main_layout.addLayout(top_layout)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)  # a panel can be resized, never hidden by accident
        self.splitter.addWidget(self._boxed("Firewall Rules", self.rules_tab))
        self.splitter.addWidget(self._boxed("Firewall Tests", self.tests_tab))
        self.splitter.setSizes([47, 53])  # proportions: the rules editor needs a bit less room
        main_layout.addWidget(self.splitter, 1)

    def update_hosts(self, all_hosts_data, hosts_for_combobox):
        """Refreshes the host lists of both panels (call it when the hosts are refreshed)."""
        self.rules_tab.update_hosts_list(hosts_for_combobox)
        self.tests_tab.update_hosts_list(all_hosts_data)

    @staticmethod
    def _boxed(title, widget):
        """Puts a widget inside a titled group box, like the other screens.

        The widget goes in a scroll area: when the panel is narrower than the widget
        needs, scroll bars appear instead of squashing its buttons and columns.
        """
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(widget)
        box = QGroupBox(title)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(scroll)
        return box

    def _toggle_orientation(self):
        if self.splitter.orientation() == Qt.Horizontal:
            self.splitter.setOrientation(Qt.Vertical)
            self.btn_orientation.setText("Side by side")
        else:
            self.splitter.setOrientation(Qt.Horizontal)
            self.btn_orientation.setText("Stack vertically")