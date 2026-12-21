import json
import subprocess
from datetime import datetime

from PyQt5.QtCore import QThread, Qt
from PyQt5.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox
from . import avaliador_ia as ia

CONFIG_IA = "config.json"  # config das IAs, na raiz do projeto


def montar_cenario(hosts):
    """Cenario a partir dos containers que a interface ja detectou."""
    cenario = []
    for h in hosts:
        def ler(*cmd, host_id=h["id"]):
            return subprocess.run(["docker", "exec", host_id, *cmd],
                                  capture_output=True, text=True, timeout=10).stdout
        cenario.append({
            "hostname": h["hostname"],
            "interfaces": h.get("interfaces", []),
            "rotas": ler("ip", "-4", "route").splitlines(),
            "roteia": ler("cat", "/proc/sys/net/ipv4/ip_forward").strip() == "1",
        })
    return json.dumps(cenario, ensure_ascii=False, indent=1)


class GeradorIA(QThread):
    """Chama a IA fora da thread da interface, para a janela nao travar."""

    def __init__(self, parent, config, modelo, hosts, enunciado):
        super().__init__(parent)
        self.config, self.modelo = config, modelo
        self.hosts, self.enunciado = hosts, enunciado
        self.arquivo, self.erro = None, ""

    def run(self):
        try:
            base = {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "run_id": ia.novo_run_id(),
                "prompt_version": ia.PROMPT_VERSION,
                "repeticao": 1,
                "modelo": self.modelo,
                "opcao": "1",
                "cenario": "coletado_pela_interface",
                "enunciado": self.enunciado,
            }
            self.arquivo = ia.opcao_1_gerar_testes(
                self.config, self.modelo, montar_cenario(self.hosts),
                ia.ler_arquivo_opcional(self.enunciado), "Não fornecido/Vazio.", None, base)
            if not self.arquivo:
                self.erro = ("A IA falhou ou não devolveu testes no formato esperado. "
                             "Veja o terminal e a pasta 'saidas'.")
                return
            # A tabela so aceita texto, e a IA as vezes devolve numeros (ex.: porta 80)
            with open(self.arquivo, encoding="utf-8") as f:
                testes = [{k: str(v) for k, v in t.items()} for t in json.load(f)]
            with open(self.arquivo, "w", encoding="utf-8") as f:
                json.dump(testes, f, indent=4, ensure_ascii=False)
        except Exception as e:  # mostra o erro na tela em vez de derrubar o programa
            self.arquivo, self.erro = None, str(e)


def gerar_testes_com_ia(tab):
    try:
        with open(CONFIG_IA, encoding="utf-8") as f:
            config = json.load(f)
        modelos = list(config["modelos_disponiveis"])
    except (OSError, ValueError, KeyError) as e:
        QMessageBox.warning(tab, "IA", f"Não foi possível ler '{CONFIG_IA}': {e}")
        return
    hosts = list(getattr(tab, "hosts_data_list", []))
    if not hosts:
        QMessageBox.warning(tab, "IA", "Nenhum host detectado. Ligue o cenário e atualize os hosts.")
        return
    enunciado, _ = QFileDialog.getOpenFileName(tab, "Enunciado da atividade", "",
                                               "Texto (*.txt *.md);;Todos (*)")
    if not enunciado:
        return
    modelo, ok = QInputDialog.getItem(tab, "IA", "Modelo:", modelos, 0, False)
    if not ok:
        return

    ia.carregar_env()
    tab.btn_ia.setEnabled(False)
    tab.btn_ia.setText("Gerando...")
    QApplication.setOverrideCursor(Qt.BusyCursor)

    def terminou():
        QApplication.restoreOverrideCursor()
        tab.btn_ia.setEnabled(True)
        tab.btn_ia.setText("Gerar testes com IA")
        if tab.gerador_ia.arquivo:
            tab.save_file_path = tab.gerador_ia.arquivo
            tab._load_from_file()  # mesma rotina do botao "Open tests"
        else:
            QMessageBox.warning(tab, "IA", tab.gerador_ia.erro)

    tab.gerador_ia = GeradorIA(tab, config, modelo, hosts, enunciado)
    tab.gerador_ia.finished.connect(terminou)
    tab.gerador_ia.start()
