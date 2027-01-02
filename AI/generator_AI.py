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

    def __init__(self, parent, config, model, hosts, statement, answer_key):
        super().__init__(parent)
        self.config, self.model = config, model
        self.hosts, self.statement = hosts, statement
        self.answer_key = answer_key  # list of tests, or None
        self.output_file, self.comparison, self.error = None, None, ""
        self.warning = ""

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
            self.output_file, self.comparison = ai.generate_tests_option(
                self.config, self.model, build_scenario(self.hosts),
                ai.read_statement(self.statement), ai.NOT_PROVIDED, self.answer_key, base)
            self.warning = base.get("warning", "")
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


def _percent(value):
    return f"{value * 100:.0f}%" if value != "" else "n/a"


def show_comparison(tab, comparison):
    """Shows how the generated tests compare with the answer key."""
    c = comparison
    summary = (
        f"Answer key: {c['n_answer_key']} tests | Generated: {c['n_generated']} tests\n\n"
        f"Coverage: {_percent(c['coverage'])}  (answer key tests the AI generated)\n"
        f"Precision: {_percent(c['precision'])}  (generated tests that are in the answer key)\n"
        f"Expected accuracy: {_percent(c['expected_accuracy'])}  (matching tests with the same Allowed/Blocked)\n"
        f"Wrongly allowed: {c['wrongly_allowed']}  (AI says Allowed, answer key says Blocked)"
    )
    sections = [
        ("WRONGLY ALLOWED", c["wrongly_allowed_tests"]),
        ("DIFFERENT EXPECTED RESULT", c["wrong_expected"]),
        ("MISSING (in the answer key, not generated)", c["missing"]),
        ("EXTRA (generated, not in the answer key)", c["extra"]),
    ]
    details = "\n\n".join(
        f"{title} ({len(items)}):\n" + "\n".join(f"  {ai.describe_test(k)}" for k in items)
        for title, items in sections if items)
    box = QMessageBox(QMessageBox.Information, "Comparison with answer key", summary, parent=tab)
    if details:
        box.setDetailedText(details)
    box.exec_()


def generate_tests(tab):
    try:
        config = ai.load_config(CONFIG_AI)
        models = list(config["available_models"])
    except (OSError, ValueError, KeyError) as e:
        QMessageBox.warning(tab, "AI", f"Could not read '{CONFIG_AI}': {e!r}")
        return
    hosts = list(getattr(tab, "hosts_data_list", []))
    if not hosts:
        QMessageBox.warning(tab, "AI", "No hosts detected. Start the scenario and refresh the hosts.")
        return
    statement, _ = QFileDialog.getOpenFileName(tab, "Activity statement", "",
                                               "Documents (*.pdf *.odt *.txt *.md);;All files (*)")
    if not statement:
        return
    model, ok = QInputDialog.getItem(tab, "AI", "Model:", models, 0, False)
    if not ok:
        return

    answer_key = None
    ask = QMessageBox.question(tab, "Answer key",
                               "Do you want to compare the generated tests with an answer key?",
                               QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
    if ask == QMessageBox.Yes:
        key_path, _ = QFileDialog.getOpenFileName(tab, "Answer key (tests JSON)", "",
                                                  "JSON Files (*.json);;All files (*)")
        if key_path:
            answer_key = ai.load_json_list(key_path)
            if answer_key is None:
                QMessageBox.warning(tab, "AI", "Invalid answer key (expected a JSON list). "
                                               "Continuing without comparison.")

    ai.load_env()
    loading = LoadingDialog(tab, model)
    worker = GeneratorAI(tab, config, model, hosts, statement, answer_key)
    tab.ai_worker = worker  # keeps a reference while the thread is running

    def on_finished():
        loading.accept()
        if not worker.output_file:
            QMessageBox.warning(tab, "AI", worker.error)
            return
        tab.save_file_path = worker.output_file
        tab._load_from_file()  # same routine as the "Open tests" button
        if worker.warning:
            QMessageBox.warning(tab, "AI", worker.warning)
        if worker.comparison:
            show_comparison(tab, worker.comparison)

    worker.finished.connect(on_finished)
    worker.start()
    loading.show()