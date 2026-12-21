import json
import os
import subprocess
from datetime import datetime

from PyQt5.QtCore import QThread, Qt
from PyQt5.QtWidgets import (QDialog, QFileDialog, QInputDialog, QLabel, QMessageBox,
                             QProgressBar, QVBoxLayout)

from . import evaluator_AI as ai

CONFIG_AI = "config.json"


def build_scenario(hosts):
    """Builds the scenario from the containers already detected by the interface."""
    scenario = []
    for host in hosts:
        def read(*cmd, host_id=host["id"]):
            return subprocess.run(["docker", "exec", host_id, *cmd],
                                  capture_output=True, text=True, timeout=10).stdout
        scenario.append({
            "hostname": host["hostname"],
            "interfaces": host.get("interfaces", []),
            "routes": read("ip", "-4", "route").splitlines(),
            "routes_traffic": read("cat", "/proc/sys/net/ipv4/ip_forward").strip() == "1",
        })
    return json.dumps(scenario, ensure_ascii=False, indent=1)


class LoadingDialog(QDialog):
    """Modal window with an animated bar, shown while the AI is working."""

    def __init__(self, parent, model):
        super().__init__(parent)
        self.setWindowTitle("Generating tests")
        self.setWindowFlags(Qt.Dialog | Qt.CustomizeWindowHint | Qt.WindowTitleHint)
        self.setModal(True)
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        label = QLabel(f"Waiting for {model} to generate the tests...\nThis may take a few minutes.")
        label.setAlignment(Qt.AlignCenter)
        layout.addWidget(label)

        bar = QProgressBar()
        bar.setRange(0, 0)  # indeterminate: we don't know how long the AI will take
        layout.addWidget(bar)

    def reject(self):
        """Ignores Esc: the window only closes when the AI finishes."""


class GeneratorAI(QThread):
    """Calls the AI outside the interface thread, so the window does not freeze."""

    def __init__(self, parent, config, model, hosts, statement):
        super().__init__(parent)
        self.config, self.model = config, model
        self.hosts, self.statement = hosts, statement
        self.output_file, self.error = None, ""

    def run(self):
        try:
            base = {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "run_id": ai.new_run_id(),
                "prompt_version": ai.PROMPT_VERSION,
                "repetition": 1,
                "model": self.model,
                "option": "1",
                "scenario": "collected_by_interface",
                "statement": os.path.basename(self.statement),
            }
            self.output_file = ai.generate_tests_option(
                self.config, self.model, build_scenario(self.hosts),
                ai.read_optional_file(self.statement), ai.NOT_PROVIDED, None, base)
            if not self.output_file:
                self.error = ("The AI failed or did not return tests in the expected format. "
                              f"Check the terminal and the '{ai.OUTPUT_DIR}' folder.")
                return
            # The table only accepts text, and the AI sometimes returns numbers (e.g. port 80)
            with open(self.output_file, encoding="utf-8") as f:
                tests = [{k: str(v) for k, v in t.items()} for t in json.load(f)]
            with open(self.output_file, "w", encoding="utf-8") as f:
                json.dump(tests, f, indent=4, ensure_ascii=False)
        except Exception as e:  # show the error on screen instead of crashing the program
            self.output_file, self.error = None, str(e)


def generate_tests(tab):
    try:
        with open(CONFIG_AI, encoding="utf-8") as f:
            config = json.load(f)
        models = list(config["available_models"])
    except (OSError, ValueError, KeyError) as e:
        QMessageBox.warning(tab, "AI", f"Could not read '{CONFIG_AI}': {e!r}")
        return
    hosts = list(getattr(tab, "hosts_data_list", []))
    if not hosts:
        QMessageBox.warning(tab, "AI", "No hosts detected. Start the scenario and refresh the hosts.")
        return
    statement, _ = QFileDialog.getOpenFileName(tab, "Activity statement", "",
                                               "Text (*.txt *.md);;All files (*)")
    if not statement:
        return
    model, ok = QInputDialog.getItem(tab, "AI", "Model:", models, 0, False)
    if not ok:
        return

    ai.load_env()
    loading = LoadingDialog(tab, model)
    worker = GeneratorAI(tab, config, model, hosts, statement)
    tab.ai_worker = worker  # keeps a reference while the thread is running

    def on_finished():
        loading.accept()
        if worker.output_file:
            tab.save_file_path = worker.output_file
            tab._load_from_file()  # same routine as the "Open tests" button
        else:
            QMessageBox.warning(tab, "AI", worker.error)

    worker.finished.connect(on_finished)
    worker.start()
    loading.show()
