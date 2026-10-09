import io
import json
import os
import tempfile
import uuid
import zipfile

import requests
from dotenv import load_dotenv
from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

load_dotenv()

API_URL = os.getenv("AGENT_API_URL")

VALID_TYPES = {
    "validar_regras": ["enunciado", "regras", "rede"],
    "sugerir_testes": ["rede", "regras", "enunciado"],
    "sugerir_regras": ["rede", "enunciado"],
}

DIALOG_FOR_ARCHIVES = {
    "enunciado": ("Select the activity prompt.", "Activity prompt (*.pdf *.txt *.json);; Todos os archives (*)"),
    "regras": ("Select the archive of rules (JSON or SH)", "Rules (*.sh *.txt *.json)"),
    "rede": (
        "Select the network scenario (JSON or ZIP of GNS3)",
        "Scenario (*.json *.zip *.gns3project);;All archives (*)",
    ),
}

MIME_PER_EXTENSION = {
    ".pdf": "application/pdf",
    ".json": "application/json",
    ".txt": "text/plain",
    ".sh": "application/x-sh",
}

def extract_topology_gns3(path_zip, pasta_saida):
    if not zipfile.is_zipfile(path_zip):
        raise ValueError("The file is neither a valid JSON nor a valid ZIP.")

    with zipfile.ZipFile(path_zip, "r") as zf:
        if "project.gns3" not in zf.namelist():
            raise ValueError("The ZIP does not contain the 'project.gns3' file.")

        with zf.open("project.gns3") as f:
            raw_data = json.loads(
                io.TextIOWrapper(f, encoding="utf-8").read()
            )

    topology = raw_data.get("topology", {})
    nodes_raw = topology.get("nodes", [])
    nomes_por_id = {n.get("node_id"): n.get("name") for n in nodes_raw}

    clean_nodes = []
    for node in nodes_raw:
        props = node.get("properties", {})
        clean_nodes.append(
            {
                "name": node.get("name"),
                "node_type": node.get("node_type"),
                "mac_address": props.get("mac_address"),
                "environment": props.get("environment"),
                "image": props.get("image"),
            }
        )

    clean_links = []
    for link in topology.get("links", []):
        connection = []
        for n in link.get("nodes", []):
            node_id = n.get("node_id")
            nome = nomes_por_id.get(node_id) or node_id
            label = n.get("label", {}).get("text", "")
            connection.append(f"{nome} ({label})")
        clean_links.append(" <---> ".join(connection))

    sanitizado = {
        "project_name": raw_data.get("name"),
        "devices": clean_nodes,
        "connections": clean_links,
    }

    path_json = os.path.join(pasta_saida, "topology_extracted.json")
    with open(path_json, "w", encoding="utf-8") as f:
        json.dump(sanitizado, f, indent=2, ensure_ascii=False)

    return path_json


def set_scenario(path, pasta_saida):
    if path.lower().endswith(".json"):
        return path
    return extract_topology_gns3(path, pasta_saida)

def proccess_answer(response):
    dados = response.json()

    if isinstance(dados, list):
        dados = dados[0]

    text = dados.get("text")
    if not text:
        return "The IA proccess the text, but didn't find any json for answer."

    text = text.strip()
    if text.startswith("```json"):
        text = text[len("```json"):].strip()
    if text.endswith("```"):
        text = text[:-3].strip()

    try:
        return json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except json.JSONDecodeError:
        return text


def ask_to_agent(chat_input, type, session_id, file_paths):
    payload = {
        "chatInput": chat_input,
        "type": type,
        "sessionId": session_id,
    }

    open_archives = []
    try:
        files = []
        for path in file_paths:
            if not os.path.exists(path):
                continue
            archive = open(path, "rb")
            open_archives.append(archive)
            nome = os.path.basename(path)
            ext = os.path.splitext(nome)[1].lower()
            mime = MIME_PER_EXTENSION.get(ext, "application/octet-stream")
            files.append(("arquivo_enviado", (nome, archive, mime)))

        if not files:
            return False, "None valid archive was founded."

        response = requests.post(API_URL, data=payload, files=files, timeout=2000)

        if response.status_code == 200:
            return True, proccess_answer(response)
        if response.status_code == 404:
            return False, (
                "Erro 404: Webhook didn't founded. "
                "Check if the workflow is ACTIVE (Published) in n8n."
            )
        return False, f"Error on server ({response.status_code}): {response.text}"

    except requests.exceptions.ConnectionError:
        return False, (
            "Unable to connect to the server."
            "Check if n8n is active and accessible at the configured URL."
        )
    except Exception as e:
        return False, f"Unexpected error: {e}"
    finally:
        for archive in open_archives:
            archive.close()


class AgentWorker(QThread):
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, question, type, session_id, file_paths, parent=None):
        super().__init__(parent)
        self.question = question
        self.type = type
        self.session_id = session_id
        self.file_paths = file_paths

    def run(self):
        ok, text = ask_to_agent(
            self.question, self.type, self.session_id, self.file_paths
        )
        self.finished_signal.emit(ok, text)

class AgentTab(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None
        self._tmp_dir = None
        self._buttons = []
        self._create_ui()

    def _create_ui(self):
        main_layout = QVBoxLayout(self)

        top_layout = QHBoxLayout()
        top_layout.addWidget(
            QLabel(
                "Select one of this options to ask for agent",
                font=QFont("Arial", 12),
            )
        )
        top_layout.addStretch(1)
        main_layout.addLayout(top_layout)

        input_box = QGroupBox("Message for the agent")
        input_box.setMaximumHeight(80)
        input_layout = QVBoxLayout(input_box)
        self.chat_input = QTextEdit()
        self.chat_input.setPlaceholderText(
            "Type your specific question/instruction for the agent (you can left null this field)"
        )
        self.chat_input.setFixedHeight(40)
        input_layout.addWidget(self.chat_input)
        main_layout.addWidget(input_box)

        options_box = QGroupBox("Options for agent")
        options_layout = QHBoxLayout(options_box)

        btn_suggest_tests = QPushButton("Suggest Tests")
        btn_suggest_rules = QPushButton("Suggest Rules")
        btn_validate_rules = QPushButton("Validate Rules")

        self._buttons = [btn_suggest_tests, btn_suggest_rules, btn_validate_rules]
        for btn in self._buttons:
            options_layout.addWidget(btn)

        main_layout.addWidget(options_box)

        self.output_box = QGroupBox("Output agent")
        output_layout = QVBoxLayout(self.output_box)
        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setFont(QFont("Monospace", 9))
        output_layout.addWidget(self.log_output)
        main_layout.addWidget(self.output_box)

        btn_suggest_tests.clicked.connect(lambda: self._run_agent("sugerir_testes"))
        btn_suggest_rules.clicked.connect(lambda: self._run_agent("sugerir_regras"))
        btn_validate_rules.clicked.connect(lambda: self._run_agent("validar_regras"))

    def _run_agent(self, type):
        if not API_URL:
            QMessageBox.critical(
                self, "Config", "AGENT_API_URL not defined on .env."
            )
            return

        question = self.chat_input.toPlainText().strip()

        selecteds = self._select_files(type)
        if selecteds is None:
            return

        self._cleanup_tmp()
        self._tmp_dir = tempfile.TemporaryDirectory()

        try:
            paths = []
            for key in VALID_TYPES[type]:
                path = selecteds[key]
                if key == "rede":
                    self.log_output.setHtml("<i>Processing scenario...</i>")
                    path = set_scenario(path, self._tmp_dir.name)
                paths.append(path)
        except Exception as e:
            self._cleanup_tmp()
            self.log_output.setHtml(
                f"<font color='red'><b>Error on proccess the scenario:</b><br>"
                f"<pre>{e}</pre></font>"
            )
            return

        self._set_busy(True)
        self.log_output.setHtml(
            f"<i>Send requesting for agent (<b>{type}</b>)... "
            f"this could take a time.</i>"
        )

        self._worker = AgentWorker(
            question, type, str(uuid.uuid4()), paths, self
        )
        self._worker.finished_signal.connect(self._on_agent_finished)
        self._worker.start()

    def _select_files(self, type):
        selecteds = {}
        for key in VALID_TYPES[type]:
            title, filter = DIALOG_FOR_ARCHIVES[key]
            path, _ = QFileDialog.getOpenFileName(self, title, "", filter)
            if not path:
                return None
            selecteds[key] = path
        return selecteds

    def _on_agent_finished(self, ok, text):
        self._set_busy(False)
        self._cleanup_tmp()

        if ok:
            self.log_output.setPlainText(text)
        else:
            self.log_output.clear()
            self.log_output.setHtml(
                f"<font color='red'><b>Error:</b><br><pre>{text}</pre></font>"
            )

    def _set_busy(self, busy):
        for btn in self._buttons:
            btn.setEnabled(not busy)

    def _cleanup_tmp(self):
        if self._tmp_dir is not None:
            self._tmp_dir.cleanup()
            self._tmp_dir = None