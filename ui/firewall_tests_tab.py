"""
Defines the 'Firewall Tests' tab for the Firewall Tester application.

This tab allows users to create, manage, and run a series of network tests
against the containers to verify firewall rules. It supports saving and
loading test suites.
"""

import json
import os
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QGroupBox, QGridLayout, QLineEdit,
    QRadioButton, QTreeWidget, QTreeWidgetItem,
    QAbstractItemView, QProgressDialog, QMessageBox, QFileDialog, QDialog, QMenu)
from PyQt5.QtGui import QColor, QBrush
from PyQt5.QtCore import Qt, QThread, pyqtSignal, QObject, QEvent
import time
from .widgets.loading_bar import LoadingBar
from AI.generator_AI import generate_tests
from .widgets.details_of_test import show_test_details
import re

class TestWorker(QObject):
    """A worker that runs firewall tests in a separate thread."""
    progress = pyqtSignal(int, str)
    item_tested = pyqtSignal(QTreeWidgetItem, dict, str)
    finished = pyqtSignal()

    def __init__(self, test_items, test_runner, hosts_map, parent=None):
        super().__init__(parent)
        self.test_items = test_items
        self.test_runner = test_runner
        self.hosts_map = hosts_map
        self.is_cancelled = False

    def _resolve_destination(self, dst_text):
        """Extracts the explicit destination IP and resolves the destination container ID."""
        dst_text = dst_text.strip()
        clean_name = dst_text.split(' (')[0].strip()

        # 1. Tenta extrair IP explícito entre parênteses, ex: "server1 (10.0.0.2)"
        ip_match = re.search(r'\((\d{1,3}(?:\.\d{1,3}){3})\)', dst_text)
        if ip_match:
            explicit_ip = ip_match.group(1)
        # 2. Ou verifica se o próprio campo é um IP direto, ex: "10.0.0.2"
        elif re.match(r'^\d{1,3}(?:\.\d{1,3}){3}$', dst_text):
            explicit_ip = dst_text
        else:
            explicit_ip = None

        container_id_destination = None
        fallback_ip = None

        # Busca direta pela chave exata no hosts_map
        if dst_text in self.hosts_map:
            container_id_destination = self.hosts_map[dst_text].get('id')
            fallback_ip = self.hosts_map[dst_text].get('ip')

        # Busca por hostname limpo ou pelo IP explícito nos dados dos hosts
        if not container_id_destination or not fallback_ip:
            for data in self.hosts_map.values():
                all_ips = data.get('ips', [])
                if (
                    data.get('hostname') == clean_name
                    or (explicit_ip and (data.get('ip') == explicit_ip or explicit_ip in all_ips))
                ):
                    if not container_id_destination:
                        container_id_destination = data.get('id')
                    if not fallback_ip:
                        fallback_ip = data.get('ip')
                    break

        destination_ip = explicit_ip or fallback_ip or clean_name
        return destination_ip, container_id_destination

    def run(self):
        """Executes the test items and emits signals for progress and results."""
        total = len(self.test_items)
        for i, item in enumerate(self.test_items):
            if self.is_cancelled:
                break

            # Usa 'i' (testes já concluídos) para não atingir 100% antes do último acabar
            progress_msg = f"Testing {i+1}/{total}: {item.text(2)} -> {item.text(3)}"
            self.progress.emit(int((i / total) * 100), progress_msg)

            _, container_id, _, dst_text, proto, _, dst_port, expected, _, _, _ = [
                item.text(c) for c in range(item.columnCount())
            ]

            destination_ip, container_id_destination = self._resolve_destination(dst_text)
            effective_port = "1" if proto.upper() == "ICMP" else dst_port

            _, result_dict = self.test_runner.run_single_test(
                container_id,
                destination_ip,
                proto,
                effective_port,
                container_id_destination,
            )

            if self.is_cancelled:
                break

            expected_back = "yes" if expected == "Allowed" else "no"
            analysis, tag = self.test_runner.analyze_test_result(expected_back, result_dict)
            self.item_tested.emit(item, analysis, tag)

        if not self.is_cancelled:
            self.progress.emit(100, "Finished!")

        self.finished.emit()

    def cancel(self):
        """Flags the worker to stop processing tests."""
        self.is_cancelled = True

class FirewallTestsTab(QWidget):
    """
    A QWidget that provides the UI for creating, running, and managing firewall tests.
    """
    # R0902: Pylint flags too many attributes. This is common for UI classes
    # where widgets are stored as instance attributes for later access.
    # R0903: This class has few public methods as it's primarily a display
    # widget updated by the main window, which is an acceptable design.
    def __init__(self, test_runner, hosts_data, config, container_manager,parent=None):
        super().__init__(parent)
        self.test_runner = test_runner
        self.hosts_data = hosts_data
        self.hosts_map = {host['hostname']: host for host in hosts_data}
        self.config = config
        self.save_file_path = None
        self.is_editing = False
        self.container_manager = container_manager

        # W0201: Initialize thread-related attributes to None
        self.progress_dialog = None
        self.thread = None
        self.worker = None

        self._setup_ui()
        self.update_hosts_list(hosts_data)
        self._set_buttons_normal_state()

    # R0915: This method is long, but it's a standard pattern for UI setup.
    # It could be broken down further, but is kept this way for clarity.
    def _setup_ui(self):
        main_layout = QVBoxLayout(self)

        input_box = QGroupBox("New test")
        input_layout = QGridLayout(input_box)
        main_layout.addWidget(input_box)

        self.src_ip_combo = QComboBox()
        self.src_ip_combo.setMinimumWidth(100)
        self.dst_ip_combo = QComboBox()
        self.dst_ip_combo.setMinimumWidth(100)
        self.dst_ip_combo.setEditable(True)
        self.protocol_combo = QComboBox()
        self.protocol_combo.addItems(["TCP", "UDP", "ICMP"])
        self.src_port_entry = QLineEdit("*")
        self.src_port_entry.setEnabled(False)
        self.dst_port_entry = QLineEdit("80")
        self.dst_port_entry.setMaximumWidth(50)
        self.expected_yes_radio = QRadioButton("Allowed")
        self.expected_no_radio = QRadioButton("Blocked")
        self.expected_yes_radio.setChecked(True)
        expected_layout = QHBoxLayout()
        expected_layout.addWidget(self.expected_yes_radio)
        expected_layout.addWidget(self.expected_no_radio)

        input_layout.addWidget(QLabel("Source:"), 0, 0)
        input_layout.addWidget(self.src_ip_combo, 1, 0)
        input_layout.addWidget(QLabel("Destination:"), 0, 1)
        input_layout.addWidget(self.dst_ip_combo, 1, 1)
        input_layout.addWidget(QLabel("Protocol:"), 0, 2)
        input_layout.addWidget(self.protocol_combo, 1, 2)
        input_layout.addWidget(QLabel("Dst Port:"), 0, 3)
        input_layout.addWidget(self.dst_port_entry, 1, 3)
        input_layout.addWidget(QLabel("Expected result:"), 0, 4)
        input_layout.addLayout(expected_layout, 1, 4)

        buttons_layout = QHBoxLayout()
        main_layout.addLayout(buttons_layout)
        self.btn_add = QPushButton("Add")
        self.btn_edit = QPushButton("Edit")
        self.btn_del = QPushButton("Delete")
        self.btn_del_all = QPushButton("Delete all")
        self.btn_details = QPushButton("Details")
        self.btn_test = QPushButton("Test selected")
        self.btn_test_all = QPushButton("Test all")

        buttons_layout.addStretch(1)
        buttons_layout.addWidget(self.btn_add)
        buttons_layout.addWidget(self.btn_edit)
        buttons_layout.addWidget(self.btn_del_all)
        buttons_layout.addWidget(self.btn_del)
        buttons_layout.addWidget(self.btn_test)
        buttons_layout.addWidget(self.btn_test_all)
        buttons_layout.addStretch(1)
        buttons_layout.addWidget(self.btn_details)

        self.tree = QTreeWidget()
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.header_labels = ["#","Container ID","Source","Destination","Protocol","Src Port","Dst Port",
            "Expected","Result","Flow","Data"
        ]

        self.tree.setHeaderLabels(self.header_labels)
        main_layout.addWidget(self.tree)
        self.tree.setColumnWidth(0, 40)
        self.tree.setColumnHidden(1, not self.config.get("show_container_id", False))
        self.tree.viewport().installEventFilter(self)

        legend_box = QGroupBox("Test Legend")
        legend_layout = QHBoxLayout(legend_box)
        main_layout.addWidget(legend_box)
        def add_legend_item(color, text):
            label_color = QLabel()
            label_color.setFixedSize(16, 16)
            label_color.setStyleSheet(f"background-color: {color}; border: 1px solid black;")
            legend_layout.addWidget(label_color)
            legend_layout.addWidget(QLabel(text))
            legend_layout.addSpacing(15)

        add_legend_item("lightgreen", "Passed (Allowed)")
        add_legend_item("lightblue", "Passed (Blocked)")
        add_legend_item("salmon", "Failed")
        add_legend_item("yellow", "Error")
        add_legend_item("orange", "Port not open on server")
        legend_layout.addStretch(1)

        file_buttons_layout = QHBoxLayout()
        main_layout.addLayout(file_buttons_layout)
        self.btn_save = QPushButton("Save tests")
        self.btn_save_as = QPushButton("Save as...")
        self.btn_load = QPushButton("Open tests")

        file_buttons_layout.addStretch(1)
        file_buttons_layout.addWidget(self.btn_save)
        file_buttons_layout.addWidget(self.btn_save_as)
        file_buttons_layout.addWidget(self.btn_load)
        self.btn_ai = QPushButton("Generate tests with AI")
        file_buttons_layout.addWidget(self.btn_ai)
        file_buttons_layout.addStretch(1)

        self.btn_add.clicked.connect(self._add_test)
        self.btn_edit.clicked.connect(self._edit_test)
        self.btn_del_all.clicked.connect(self._delete_all_test)
        self.btn_del.clicked.connect(self._delete_test)
        self.btn_details.clicked.connect(self._show_test_details)
        self.btn_test.clicked.connect(self._run_selected_test)
        self.btn_test_all.clicked.connect(self._run_all_tests)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)
        self.tree.itemSelectionChanged.connect(self._on_item_selected)
        self.tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.btn_save.clicked.connect(self._save_tests)
        self.btn_save_as.clicked.connect(self._save_tests_as)
        self.btn_load.clicked.connect(self._open_tests)
        self.btn_ai.clicked.connect(lambda: generate_tests(self))
        

    def _show_context_menu(self, position):
        """Right-click menu on a test: view its details or edit it."""
        item = self.tree.itemAt(position)
        if item is None or self.is_editing:
            return
        # Act on the test under the cursor only, even if several were selected
        self.tree.clearSelection()
        item.setSelected(True)

        menu = QMenu(self)
        action_details = menu.addAction("View details")
        action_edit = menu.addAction("Edit")
        chosen = menu.exec_(self.tree.viewport().mapToGlobal(position))
        if chosen == action_details:
            self._show_test_details()
        elif chosen == action_edit:
            self._edit_test()

    def _show_test_details(self):
        """Opens a window with all the details of the selected test."""
        selected_items = self.tree.selectedItems()
        if len(selected_items) == 1:
            show_test_details(self, selected_items[0], self.header_labels)

    def _run_selected_test(self):
        selected_items = self.tree.selectedItems()

        if not selected_items:
            return

        ports_not_open = self._check_ports_server(selected_items)
        if ports_not_open:
            msg = QMessageBox(self)
            msg.setWindowTitle("Info")
            msg.setText("There are unopened ports on some hosts. Would you like to open these ports before running the tests?")
            msg.setIcon(QMessageBox.Information)
            msg.addButton("Yes", QMessageBox.AcceptRole)
            msg.addButton("No", QMessageBox.RejectRole)
            result = msg.exec_()
            if result == QMessageBox.AcceptRole:
                self._open_ports_on_servers(ports_not_open)
                popup = LoadingBar(title="Wait", message="Adding ports on hosts", time=3000)
                popup.exec_()

        self._reset_items_appearance(selected_items)
        self.tree.clearSelection()
        self.progress_dialog = DraggableDialog("Running tests", "Cancel", 0, 100, self)
        self.progress_dialog.setWindowTitle("Processing tests")
        self.progress_dialog.setWindowModality(Qt.NonModal)
        self.progress_dialog.setMinimumDuration(0)
        self.progress_dialog.setAutoClose(False)
        
        self.btn_test.setEnabled(False)
        self.btn_test_all.setEnabled(False)
        self.btn_del.setEnabled(False)
        self.btn_del_all.setEnabled(False)

        self.thread = QThread()
        self.worker = TestWorker(selected_items, self.test_runner, self.hosts_map)
        self.worker.moveToThread(self.thread)

        def on_cancel():
            self.worker.cancel()
            self.progress_dialog.close()

        self.thread.started.connect(self.worker.run)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)
        self.worker.item_tested.connect(self._update_tree_item)
        self.worker.progress.connect(self._update_progress_dialog)
        self.progress_dialog.canceled.connect(on_cancel)
        self.thread.finished.connect(self.progress_dialog.close)

        self.thread.finished.connect(self._clear_selection_and_reset_buttons)

        self.thread.start()
        
        self.progress_dialog.show()
        
    # def _add_port_on_server(self, container_id: str, protocol: str, port: str): 
    #     '''
    #     Add a new port on container specified.

    #     Args:
    #         container_id (str): The ID of the server container.
    #         protocol (str): The protocol to use (TCP, UDP).
    #         port (str): The port to be opened.

    #     Returns:
    #         tuple: A tuple containing a boolean indicating success and a message.
    #     '''
    #     ports_on_host = self.container_manager.get_host_ports(container_id)
    #     ports_on_host.append((protocol,port))

    #     local_path = self.config.get("server_ports_file")
    #     return self.container_manager.update_host_ports(container_id, ports_on_host, local_path)

    def _reset_items_appearance(self, items):
        """Resets the background color and result columns of the given test items."""
        for item in items:
            item.setText(8, "-")
            item.setText(9, "")
            item.setText(10, "")
            for col in range(item.columnCount()):
                item.setBackground(col, QBrush(Qt.NoBrush))

    def _paint_test_result(self, item, analysis_dict, tag, clear_selection=True):
        print(f"\nResult: {analysis_dict['result']}")
        print(f"Container ID: {item.text(1)}")
        print(f"Flow: {analysis_dict['data']}")

        item.setText(8, analysis_dict['result'])
        item.setText(9, analysis_dict['flow'])
        item.setText(10, analysis_dict['data'])

        color_map = {
            "yes": "lightgreen", "yesFail": "lightblue",
            "no": "salmon", "error": "yellow", "portNotOpen": "orange"
        }
        color = QColor(color_map.get(tag, "transparent"))
        for i in range(item.columnCount()):
            item.setBackground(i, QBrush(color))
            
        self.tree.scrollToItem(item)
        
        if clear_selection:
            self._clear_selection_and_reset_buttons()

    def _update_tree_item(self, item, analysis_dict, tag):
        if self.progress_dialog and not self.progress_dialog.isVisible():
            return
        
        is_batch = self.progress_dialog is not None and self.progress_dialog.isVisible()
        self._paint_test_result(item, analysis_dict, tag, clear_selection=not is_batch)
        
    def _check_ports_server(self, list_test):
        """Check whether the destination hosts in a test list have the required ports open.

        Args:
            list_test (list[QTreeWidgetItem]): A list of test items selected in the UI.

        Returns:
            dict: A mapping where each destination container ID maps to a list of
                    (protocol, port) tuples for ports that are not open on that container.
        """

        ports_not_open = {}

        for item in list_test:
            _, _, _, dst_hostname, proto, _, dst_port, _, _, _, _ = [
                item.text(c) for c in range(item.columnCount())
            ]
            if proto.upper() != "ICMP":
                container_id_destination = self.hosts_map.get(dst_hostname, {}).get('id')
                result = self.container_manager.check_port_open(container_id_destination, dst_port, proto)
                
                if not result:
                    if container_id_destination not in ports_not_open:
                        ports_not_open[container_id_destination] = []
                    
                    port_tuple = (proto.upper(), int(dst_port))
                    if port_tuple not in ports_not_open[container_id_destination]:
                        ports_not_open[container_id_destination].append(port_tuple)
        
        return ports_not_open

    def _open_ports_on_servers(self, servers_and_ports_to_open):
        """Open missing ports on destination server containers.

        Args:
            servers_and_ports_to_open (dict): A dictionary mapping a destination container ID
                                                to a list of (protocol, port) tuples that must be opened.

        Returns:
            None

        Side effects:
            Attempts to open the configured ports by updating the host port configuration
            via the container manager. If an update fails, shows a warning dialog.
        """
        
        for container_id, ports in servers_and_ports_to_open.items():
            ports_on_host = self.container_manager.get_host_ports(container_id)
            
            for proto, port in ports:
                new_port = (proto.upper(), str(port))
                if new_port not in ports_on_host:
                    ports_on_host.append(new_port)
            
            unique_ports = []
            seen = set()
            for prot, p in ports_on_host:
                identifier = f"{prot.upper()}:{str(p)}"
                if identifier not in seen:
                    seen.add(identifier)
                    unique_ports.append((prot, str(p)))
            
            local_path = self.config.get("server_ports_file")
            result, msg = self.container_manager.update_host_ports(container_id, unique_ports, local_path)
            
            if not result: 
                QMessageBox.warning(self, "Error", f"Error while open port on server {container_id}")
                print(f"Error while open port on server {container_id}\n{msg}")

    def _run_all_tests(self):
        tests_to_run = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        if not tests_to_run:
            print("No tests to run.")
            return
        
        result_check_ports_not_open = self._check_ports_server(tests_to_run)
        if(result_check_ports_not_open):
            msg = QMessageBox(self)
            msg.setWindowTitle("Info")
            msg.setText(f"There are unopened ports on some hosts. Would you like to open these ports before running the tests?")
            msg.setIcon(QMessageBox.Information)
            msg.addButton("Yes", QMessageBox.AcceptRole)
            msg.addButton("No", QMessageBox.RejectRole)
            result = msg.exec_()
            if result == QMessageBox.AcceptRole:
                self._open_ports_on_servers(result_check_ports_not_open)
                popup = LoadingBar(title="Wait", message=f"Adding port on hosts", time=3000)
                popup.exec_()
            
        self._reset_items_appearance(tests_to_run)
        self.tree.clearSelection()
        self.progress_dialog = DraggableDialog("Running tests", "Cancel", 0, 100, self)
        self.progress_dialog.setWindowTitle("Processing tests")
        self.progress_dialog.setWindowModality(Qt.NonModal)
        self.progress_dialog.setMinimumDuration(0)
        self.progress_dialog.setAutoClose(False) 
        
        self.btn_test.setEnabled(False)
        self.btn_test_all.setEnabled(False)
        self.btn_del.setEnabled(False)
        self.btn_del_all.setEnabled(False)
        
        self.thread = QThread()
        self.worker = TestWorker(tests_to_run, self.test_runner, self.hosts_map)
        self.worker.moveToThread(self.thread)
        
        def on_cancel():
            self.worker.cancel()
            self.progress_dialog.close()
        
        self.thread.started.connect(self.worker.run)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)
        self.worker.item_tested.connect(self._update_tree_item)
        self.worker.progress.connect(self._update_progress_dialog)
        self.progress_dialog.canceled.connect(on_cancel)
        self.thread.finished.connect(self.progress_dialog.close)
        

        self.thread.finished.connect(self._clear_selection_and_reset_buttons)

        self.thread.start()
        
        self.progress_dialog.show()

    def mouseReleaseEvent(self, event):
        self.dragging = False
        super().mouseReleaseEvent(event)   
        
    def _update_progress_dialog(self, value, text):
        """Updates the progress dialog's value and label text."""
        self.progress_dialog.setValue(value)
        self.progress_dialog.setLabelText(text)

    def _add_test(self):
        if not self._validate_inputs():
            return

        src_text = self.src_ip_combo.currentText()
        container_id = self.hosts_map.get(src_text, {}).get('id', 'N/A')

        values = [
            str(self.tree.topLevelItemCount() + 1),
            container_id,
            src_text,
            self.dst_ip_combo.currentText(),
            self.protocol_combo.currentText(),
            self.src_port_entry.text(),
            self.dst_port_entry.text(),
            "Allowed" if self.expected_yes_radio.isChecked() else "Blocked",
            "-", "", ""
        ]

        new_item = QTreeWidgetItem(values)
        self.tree.addTopLevelItem(new_item)
        self._clear_selection_and_reset_buttons()
    
    def _edit_test(self):
        if not self.is_editing:
            selected_items = self.tree.selectedItems()
            if not selected_items:
                return
            if len(selected_items) > 1:
                QMessageBox.information(
                    self,
                    "Select one item",
                    "Please select only one test item to edit."
                )
                return
            
            self.is_editing = True
            self.btn_edit.setText("Save edit")
            self.btn_add.setEnabled(False)
            self.btn_del.setEnabled(False)
            self.btn_del_all.setEnabled(False)
            self.btn_test.setEnabled(False)
            self.btn_test_all.setEnabled(False)
            self.tree.setEnabled(False)            
            self.src_ip_combo.setFocus()
            
        else:
            if not self._validate_inputs():
                return

            item = self.tree.selectedItems()[0]
            
            src_text = self.src_ip_combo.currentText()
            container_id = self.hosts_map.get(src_text, {}).get('id', 'N/A')

            item.setText(1, container_id)
            item.setText(2, src_text)
            item.setText(3, self.dst_ip_combo.currentText())
            item.setText(4, self.protocol_combo.currentText())
            item.setText(6, self.dst_port_entry.text())
            item.setText(7, "Allowed" if self.expected_yes_radio.isChecked() else "Blocked")
            
            for i in range(8, 11):
                item.setText(i, "" if i > 8 else "-")
                item.setBackground(i, QBrush(QColor("transparent")))
            
            self.is_editing = False
            self.btn_edit.setText("Edit")
            self.tree.setEnabled(True)           
            self._clear_selection_and_reset_buttons()
            
    def _delete_all_test(self):
        if self.tree.topLevelItemCount() == 0:
            return

        reply = QMessageBox.question(self, "Delete all tests", 
            "Are you sure you want to delete ALL tests from the list?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        
        if reply == QMessageBox.Yes:
            self.tree.clear() 
            self._set_buttons_normal_state()

    def _delete_test(self):
        selected_items = self.tree.selectedItems()
        if not selected_items:
            return

        reply = QMessageBox.question(self, "Delete test", 
            "Are you sure you want to delete the selected test?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if reply == QMessageBox.Yes:
            item = selected_items[0]
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
            self._renumber_tests()
            self._set_buttons_normal_state()

    def _renumber_tests(self):
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setText(0, str(i + 1))
            
    def _on_item_double_clicked(self):
        self.src_ip_combo.setFocus()
        self._edit_test()
        
    def _on_item_selected(self):
        selected_items = self.tree.selectedItems()
        if not selected_items:
            self._set_buttons_normal_state()
            return

        item = selected_items[0]
        self.src_ip_combo.setCurrentText(item.text(2))
        self.dst_ip_combo.setCurrentText(item.text(3))
        self.protocol_combo.setCurrentText(item.text(4))
        self.dst_port_entry.setText(item.text(6))
        
        if item.text(7).lower() == "allowed":
            self.expected_yes_radio.setChecked(True)
        else:
            self.expected_no_radio.setChecked(True)

        self.btn_edit.setText("Edit")
        self.btn_edit.setEnabled(True)
        self.btn_del_all.setEnabled(True)
        self.btn_del.setEnabled(True)
        self.btn_test.setEnabled(True)
        self.btn_details.setEnabled(len(selected_items) == 1)

    def _validate_inputs(self):
        try:
            port = int(self.dst_port_entry.text())
            if not (1 <= port <= 65535):
                QMessageBox.warning(self, "Invalid input", "The destination port must be a number between 1 and 65535.")
                return False
        except ValueError:
            if self.protocol_combo.currentText() != "ICMP":
                QMessageBox.warning(self, "Invalid input", "The destination port must be a number.")
                return False

        destination = self.dst_ip_combo.currentText()
        known_hosts = [self.src_ip_combo.itemText(i) for i in range(self.src_ip_combo.count())]

        if destination not in known_hosts:
            # pylint: disable=protected-access
            if not self.test_runner._extract_destination_host(destination):
                QMessageBox.warning(self, "Invalid destination",
                                    "The destination must be a host from the list, a valid IP address, or a domain.")
                return False

            if self.protocol_combo.currentText() != "ICMP":
                QMessageBox.warning(self, "Invalid Protocol for external destination", "Only the ICMP protocol (ping) can be used for external destinations.")
                return False

        return True

    def _set_buttons_normal_state(self):
        """Resets input fields and button states to their default."""
        
        self.btn_add.setEnabled(True)
        self.btn_edit.setEnabled(False)
        self.btn_del_all.setEnabled(True)
        self.btn_del.setEnabled(False)
        self.btn_details.setEnabled(False)
        self.btn_test.setEnabled(False)
        self.btn_test_all.setEnabled(self.tree.topLevelItemCount() > 0)
        
        self.is_editing = False
        self.btn_edit.setText("Edit")
        self.tree.setEnabled(True)

    def update_hosts_list(self, hosts_data_tuples):
        """Updates the host dropdowns with the latest list of available hosts."""
        self.hosts_data_list = hosts_data_tuples
        self.hosts_map = {}
        display_names = []

        for host in self.hosts_data_list:
            hostname = host.get('hostname', 'N/A')
            host_id = host.get('id', 'N/A')
            raw_ips = host.get('ip', 'N/A')

            if raw_ips and raw_ips != 'N/A':
                ip_list = [ip.strip() for ip in raw_ips.split(',')]
            else:
                ip_list = ['N/A']

            for ip in ip_list:
                if ip == 'N/A':
                    display_text = hostname
                    ip_to_store = hostname
                else:
                    display_text = f"{hostname} ({ip})"
                    ip_to_store = ip

                display_names.append(display_text)

                self.hosts_map[display_text] = {
                    'id': host_id,
                    'hostname': hostname,
                    'ip': ip_to_store 
                }

        current_src = self.src_ip_combo.currentText()
        current_dst = self.dst_ip_combo.currentText()

        self.src_ip_combo.clear()
        self.src_ip_combo.addItems(display_names)
        
        self.dst_ip_combo.clear()
        self.dst_ip_combo.addItems(display_names)
        
        if current_src in display_names:
            self.src_ip_combo.setCurrentText(current_src)
        else:
            self.src_ip_combo.setCurrentIndex(-1)
            
        if current_dst in display_names:
            self.dst_ip_combo.setCurrentText(current_dst)
        else:
            self.dst_ip_combo.setCurrentIndex(-1)

    def _save_tests_as(self):
        file_path, _ = QFileDialog.getSaveFileName(
            self, 
            "Save test file", 
            "",  
            "JSON Files (*.json);;All Files (*)"
        )
        

        if file_path:
            self.save_file_path = file_path
            self._save_tests()

    def _save_tests(self):
        if not self.save_file_path:
            self._save_tests_as()
            return

        tests_data = []
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            test_dict = {}
            for j, key in enumerate(self.header_labels):
                test_dict[key] = item.text(j)
            
            src_text = item.text(2)
            test_dict['src_hostname_only'] = self._extract_hostname_from_combo_text(src_text)
            
            tests_data.append(test_dict)

        try:
            with open(self.save_file_path, "w", encoding="utf-8") as f:
                json.dump(tests_data, f, indent=4, ensure_ascii=False)
            QMessageBox.information(self, "Sucess", f"Tests saved at:\n{self.save_file_path}")
        except (IOError, TypeError) as e:
            QMessageBox.critical(self, "Error", f"Could not save the file:\n{e}")

    def _open_tests(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, 
            "Open test files", 
            "", 
            "JSON Files (*.json);;All Files (*)"
        )
        if file_path:
            self.save_file_path = file_path
            self._load_from_file()

    def _load_from_file(self):
            if not self.save_file_path or not os.path.exists(self.save_file_path):
                QMessageBox.warning(self, "Error", "Could not find load file.")
                return

            reply = QMessageBox.question(self, "Load testd",
                "This action will clear all current tests in the table. Do you want to continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if reply == QMessageBox.No:
                return

            try:
                with open(self.save_file_path, "r", encoding="utf-8") as f:
                    tests_data = json.load(f)

                self.tree.clear()
                replacements = {}
                total_tests = len(tests_data)
                was_aborted = False

                def extract_explicit_ip(text):
                    text = text.strip()
                    match = re.search(r'\((\d{1,3}(?:\.\d{1,3}){3})\)', text)
                    if match:
                        return match.group(1)
                    if re.match(r'^\d{1,3}(?:\.\d{1,3}){3}$', text):
                        return text
                    return None

                def resolve_host(hostname, current_idx):
                    if not hostname:
                        return "", ""

                    new_id, new_display_text = self._find_container_data_by_hostname(hostname)
                    if new_id:
                        return new_id, new_display_text

                    if hostname in replacements:
                        return replacements[hostname]

                    user_id, user_text, action = self._ask_user_for_source_host(
                        hostname, current_idx=current_idx, total_count=total_tests
                    )

                    if action == 'abort':
                        raise StopIteration("Aborted")
                    elif action == 'update':
                        replacements[hostname] = (user_id, user_text)
                        return user_id, user_text
                    else:
                        replacements[hostname] = (None, None)
                        return None, None

                for i, test in enumerate(tests_data):
                    try:
                        src_orig_text = test.get("Source", test.get("Origem", ""))
                        src_explicit_ip = extract_explicit_ip(src_orig_text)
                        src_hostname = test.get("src_hostname_only")
                        if not src_hostname:
                            src_hostname = self._extract_hostname_from_combo_text(src_orig_text)

                        dst_orig_text = test.get("Destination", test.get("Destino", ""))
                        dst_explicit_ip = extract_explicit_ip(dst_orig_text)
                        is_dst_raw_ip = bool(re.match(r'^\d{1,3}(?:\.\d{1,3}){3}$', dst_orig_text.strip()))
                        dst_hostname = "" if is_dst_raw_ip else self._extract_hostname_from_combo_text(dst_orig_text)

                        final_src_id, final_src_text = resolve_host(src_hostname, i + 1)
                        if final_src_id is None and src_hostname in replacements:
                            continue

                        # Preserva o IP original do JSON no Source (ex: "client1 (10.0.0.5)")
                        if final_src_text and src_explicit_ip:
                            resolved_src_name = self._extract_hostname_from_combo_text(final_src_text)
                            final_src_text = f"{resolved_src_name} ({src_explicit_ip})"

                        if is_dst_raw_ip:
                            final_dst_text = dst_orig_text.strip()
                        else:
                            final_dst_id, final_dst_text = resolve_host(dst_hostname, i + 1)
                            if not final_dst_text:
                                final_dst_text = dst_orig_text
                            elif dst_explicit_ip:
                                resolved_dst_name = self._extract_hostname_from_combo_text(final_dst_text)
                                final_dst_text = f"{resolved_dst_name} ({dst_explicit_ip})"

                        protocol = test.get("Protocol", test.get("Protocolo", ""))
                        src_port = test.get("Src Port", test.get("P. Origem", ""))
                        dst_port = test.get("Dst Port", test.get("P. Destino", ""))
                        expected = test.get("Expected", test.get("Esperado", ""))

                        values = [
                            test.get("#", ""),
                            final_src_id,
                            final_src_text,
                            final_dst_text,
                            protocol,
                            src_port,
                            dst_port,
                            expected,
                            "-", "", ""
                        ]
                        self.tree.addTopLevelItem(QTreeWidgetItem(values))

                    except StopIteration:
                        was_aborted = True
                        break

                if was_aborted:
                    QMessageBox.information(self, "Canceled", "Import canceled by the user.")
                else:
                    self._renumber_tests()
                    self._set_buttons_normal_state()
                    QMessageBox.information(self, "Success", "Tests loaded and synchronized.")

            except (IOError, json.JSONDecodeError) as e:
                QMessageBox.critical(self, "Error", f"Could not load the file:\n{e}")
            
    def _clear_selection_and_reset_buttons(self):
        self.tree.clearSelection()
        self._set_buttons_normal_state()
         
    def eventFilter(self, source, event):
        if event.type() == QEvent.MouseButtonPress and source is self.tree.viewport():
            item = self.tree.itemAt(event.pos())
            if item is None:
                self._clear_selection_and_reset_buttons()
        return super().eventFilter(source, event)
    
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.is_editing:
            self._clear_selection_and_reset_buttons()
        else:
            super().keyPressEvent(event)
            
    def _extract_hostname_from_combo_text(self, text):
        return text.split(' (')[0] if ' (' in text else text

    def _find_container_data_by_hostname(self, search_hostname):
        for display_text, data in self.hosts_map.items():
            if data['hostname'] == search_hostname:
                return data['id'], display_text
        return None, None

    def _ask_user_for_source_host(self, source_hostname, current_idx=1, total_count=1):
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Resolving Host Conflicts ({current_idx} of {total_count})")
        dialog.setMinimumWidth(400)
        layout = QVBoxLayout(dialog)

        msg = (f"Warning: The source host '{source_hostname}' saved in the file"
                f"was not found in the current environment."
                f"Please select a corresponding host from the list below"
                f"to update the test,"
                f"or click 'Ignore' to skip this test.")
        layout.addWidget(QLabel(msg))

        combo = QComboBox()
        available_hosts = list(self.hosts_map.keys())
        combo.addItems(available_hosts)
        layout.addWidget(combo)
        
        result_state = {"id": None, "name": None, "action": "abort"}

        btn_layout = QHBoxLayout()
        btn_select = QPushButton("Select and update")
        btn_ignore = QPushButton("Ignore test")
        btn_canceled = QPushButton("Cancel all tests")
        btn_layout.addWidget(btn_select)
        btn_layout.addWidget(btn_ignore)
        btn_layout.addWidget(btn_canceled)
        layout.addLayout(btn_layout)

        def on_select():
            selected_text = combo.currentText()
            new_id = self.hosts_map.get(selected_text, {}).get('id')
            result_state["id"] = new_id
            result_state["name"] = selected_text
            result_state["action"] = "update"
            dialog.accept()

        def on_ignore():
            result_state["action"] = "skip"
            dialog.accept()
        
        def on_cancel():
            result_state["action"] = "abort"
            dialog.reject()

        btn_select.clicked.connect(on_select)
        btn_ignore.clicked.connect(on_ignore)
        btn_canceled.clicked.connect(on_cancel)
        
        dialog.exec_()
        return result_state["id"], result_state["name"], result_state["action"]
    
    def _find_ip_by_hostname(self, hostname):
        if hostname in self.hosts_map:
            return self.hosts_map[hostname]['ip']
            
        clean_hostname = hostname.split(' (')[0].strip()
        
        for data in self.hosts_map.values():
            if data['hostname'] == clean_hostname:
                return data['ip']

        return clean_hostname
    
class DraggableDialog(QProgressDialog):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.dragging = False
        self.offset = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.dragging = True
            self.offset = event.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.dragging and self.offset:
            self.move(self.pos() + event.pos() - self.offset)
        super().mouseMoveEvent(event)