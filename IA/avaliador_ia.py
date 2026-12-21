import argparse
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime

import requests

PROMPT_VERSION = "v1"  # mude ao alterar os prompts, para comparar execuções de versões diferentes
CSV_PATH = "metricas_execucoes.csv"
SAIDAS_DIR = "saidas"
MAX_RETRIES = 3

RESULT_PASS = {"pass", "passed", "ok", "success", "sucesso", "aprovado"}
RESULT_FAIL = {"fail", "failed", "error", "erro", "falhou", "reprovado"}

MODEL_MAP = {
    "claude-opus-5-5": "claude-opus-5-5",
    "claude-3-7-sonnet": "claude-3-7-sonnet-20250219",
    "claude-3-5-sonnet": "claude-3-5-sonnet-20241022",
    "gemini-2.5-flash": "gemini-2.5-flash",
    "gemini-3.8-flash": "gemini-3.8-flash",
}

CAMPOS = [
    # identificação e parâmetros
    "timestamp", "run_id", "prompt_version", "repeticao", "modelo", "provedor", "modelo_api",
    "opcao", "sub_opcao", "cenario", "enunciado", "temperature", "num_ctx", "max_tokens",
    # desempenho
    "tempo_total_s", "tempo_geracao_s", "load_s", "tokens_in", "tokens_out", "tokens_por_s",
    "tentativas", "erro",
    # qualidade - opção 1 (comparação com gabarito)
    "json_valido", "schema_ok", "n_gerados", "n_gabarito", "cobertura", "precisao",
    "acerto_expected", "permitidos_indevidos",
    # qualidade - opção 2
    "percentual_ia", "script_gerado", "sh_sintaxe_ok", "usou_variaveis", "n_regras_iptables",
    # verdade de campo (preenchido depois com --registrar)
    "testes_total", "testes_pass", "taxa_aprovacao_real", "nota_humana",
    "arquivo_saida",
]

FIREWALL_TESTER_SCHEMA_EXAMPLE = [
    {
        "#": "1",
        "Container ID": "c053afc938b0",
        "Source": "Host-1 (10.1.0.1)",
        "Destination": "Host-3 (172.16.2.3)",
        "Protocol": "TCP",
        "Src Port": "*",
        "Dst Port": "443",
        "Expected": "Allowed",
        "Result": "Pending",
        "Flow": "Sent/Received",
        "Data": "{}",
        "src_hostname_only": "Host-1",
    }
]
SCHEMA_OBRIGATORIO = {"Source", "Destination", "Protocol", "Dst Port", "Expected"}


# ----------------------------------------------------------------------------
# Utilidades
# ----------------------------------------------------------------------------
def carregar_configuracao(caminho_config="config.json"):
    if not os.path.exists(caminho_config):
        print(f"[ERRO] Arquivo de configuração '{caminho_config}' não encontrado.")
        sys.exit(1)
    with open(caminho_config, "r", encoding="utf-8") as f:
        return json.load(f)


def ler_arquivo_opcional(caminho):
    if caminho and os.path.exists(caminho):
        with open(caminho, "r", encoding="utf-8") as f:
            return f.read()
    return "Não fornecido/Vazio."


def carregar_env(caminho=".env"):
    """Lê um arquivo .env (CHAVE=valor) e coloca em os.environ, sem sobrescrever o que já existe."""
    if not os.path.exists(caminho):
        return
    with open(caminho, "r", encoding="utf-8") as f:
        for linha in f:
            linha = linha.strip()
            if not linha or linha.startswith("#") or "=" not in linha:
                continue
            if linha.startswith("export "):
                linha = linha[len("export "):]
            nome, valor = linha.split("=", 1)
            valor = valor.strip().strip('"').strip("'")
            os.environ.setdefault(nome.strip(), valor)


# variáveis de ambiente aceitas para cada provedor (a primeira encontrada vale)
ENV_KEYS = {
    "anthropic": ["ANTHROPIC_API_KEY"],
    "google": ["GOOGLE_API_KEY", "GEMINI_API_KEY"],
}

def obter_api_key(config, provedor):
    for nome in ENV_KEYS.get(provedor, []):
        if os.environ.get(nome):
            return os.environ[nome]
    chave = config.get("api_keys", {}).get(provedor, "")
    if chave and not chave.startswith("SUA_CHAVE"):
        return chave
    raise ValueError(f"Chave de API do provedor '{provedor}' não encontrada "
                     f"(defina {ENV_KEYS[provedor][0]} no .env).")


def provedor_do_modelo(chave):
    if chave.startswith("claude"):
        return "anthropic"
    if chave.startswith("gemini"):
        return "google"
    return "ollama"  # qualquer outro nome (gpt-oss:120b, qwen3.5:9b, ...) vai para o servidor Ollama


def novo_run_id():
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]

def caminho_saida(tipo, chave, extensao):
    modelo = re.sub(r"[^A-Za-z0-9.\-]+", "-", chave).strip("-")
    data = datetime.now().strftime("%d-%m-%y")
    base = os.path.join(SAIDAS_DIR, f"{tipo}_{data}_{modelo}")
    caminho = f"{base}.{extensao}"
    n = 2
    while os.path.exists(caminho):
        caminho = f"{base}_{n}.{extensao}"
        n += 1
    return caminho

# CSV
def escrever_linha_csv(linha):
    existe = os.path.exists(CSV_PATH)
    if existe:
        with open(CSV_PATH, newline="", encoding="utf-8") as f:
            cabecalho = next(csv.reader(f), [])
        if cabecalho != CAMPOS:  # esquema mudou: preserva o arquivo antigo
            os.rename(CSV_PATH, f"{CSV_PATH}.bak-{int(time.time())}")
            existe = False
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS, extrasaction="ignore")
        if not existe:
            w.writeheader()
        w.writerow(linha)


def atualizar_linha_csv(run_id, novos_campos):
    if not os.path.exists(CSV_PATH):
        print(f"[ERRO] '{CSV_PATH}' não existe.")
        return False
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        linhas = list(csv.DictReader(f))
    achou = False
    for l in linhas:
        if l["run_id"] == run_id:
            l.update(novos_campos)
            achou = True
    if not achou:
        print(f"[ERRO] run_id '{run_id}' não encontrado no CSV.")
        return False
    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS, extrasaction="ignore")
        w.writeheader()
        w.writerows(linhas)
    return True


# ----------------------------------------------------------------------------
# Chamada às IAs (retorna texto + métricas)
# ----------------------------------------------------------------------------
def _chamar_anthropic(config, modelo, system_prompt, user_prompt, m):
    from anthropic import Anthropic

    client = Anthropic(api_key=obter_api_key(config, "anthropic"))
    r = client.messages.create(
        model=modelo,
        max_tokens=m["max_tokens"],
        system=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
    )
    texto = "".join(b.text for b in r.content if getattr(b, "type", None) == "text")
    m["tokens_in"] = getattr(r.usage, "input_tokens", "")
    m["tokens_out"] = getattr(r.usage, "output_tokens", "")
    return texto or str(r.content)


def _chamar_google(config, modelo, system_prompt, user_prompt, m):
    from google import genai

    client = genai.Client(api_key=obter_api_key(config, "google"))
    r = client.models.generate_content(
        model=modelo,
        contents=user_prompt,
        config={"system_instruction": system_prompt, "temperature": m["temperature"]},
    )
    um = getattr(r, "usage_metadata", None)
    if um:
        m["tokens_in"] = getattr(um, "prompt_token_count", "")
        m["tokens_out"] = getattr(um, "candidates_token_count", "")
    return r.text


def _chamar_ollama(config, chave, modelo, system_prompt, user_prompt, m):
    ocfg = config.get("ollama", {})
    base = ocfg.get("base_url", "http://localhost:11434").rstrip("/")
    timeout = ocfg.get("timeout_s", 1800)
    payload = {
        "model": modelo,
        "stream": False,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "options": {
            "temperature": m["temperature"],
            "num_ctx": m["num_ctx"],
            "num_predict": ocfg.get("num_predict", 16384),
        },
    }
    think = ocfg.get("think", {}).get(chave)
    if think is not None:
        payload["think"] = think

    r = requests.post(f"{base}/api/chat", json=payload, timeout=timeout)
    # modelo que não suporta "think" devolve 400: repete sem esse parâmetro
    if r.status_code == 400 and "think" in payload and "think" in r.text.lower():
        print("[!] Este modelo não suporta 'think'; repetindo a chamada sem esse parâmetro.")
        payload.pop("think")
        r = requests.post(f"{base}/api/chat", json=payload, timeout=timeout)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")  # motivo real devolvido pelo Ollama
    d = r.json()

    ns = 1e9
    m["tokens_in"] = d.get("prompt_eval_count", "")
    m["tokens_out"] = d.get("eval_count", "")
    if d.get("eval_duration"):
        m["tempo_geracao_s"] = round(d["eval_duration"] / ns, 2)
        if d.get("eval_count"):
            m["tokens_por_s"] = round(d["eval_count"] / (d["eval_duration"] / ns), 2)
    if d.get("load_duration") is not None:
        m["load_s"] = round(d["load_duration"] / ns, 2)  # alto = modelo estava "frio"

    texto = d.get("message", {}).get("content", "")
    return re.sub(r"<think>.*?</think>", "", texto, flags=re.DOTALL).strip()


def chamar_ia(config, chave, system_prompt, user_prompt):
    """Retorna (texto|None, métricas). Não encerra o programa em caso de erro, para permitir benchmark em lote."""
    provedor = provedor_do_modelo(chave)
    modelo = MODEL_MAP.get(chave, chave)
    ocfg = config.get("ollama", {})
    m = {
        "provedor": provedor,
        "modelo_api": modelo,
        "temperature": "default" if provedor == "anthropic" else config.get("temperature", 0.1),
        "num_ctx": ocfg.get("num_ctx", 32768) if provedor == "ollama" else "",
        "max_tokens": config.get("max_tokens", 8192),
        "tokens_in": "", "tokens_out": "", "tempo_geracao_s": "", "load_s": "",
        "tokens_por_s": "", "tentativas": 0, "erro": "",
    }
    print(f"[*] Processando requisição com o modelo {modelo} ({provedor.upper()})...")

    texto = None
    inicio = time.perf_counter()
    for tentativa in range(1, MAX_RETRIES + 1):
        m["tentativas"] = tentativa
        try:
            if provedor == "anthropic":
                texto = _chamar_anthropic(config, modelo, system_prompt, user_prompt, m)
            elif provedor == "google":
                texto = _chamar_google(config, modelo, system_prompt, user_prompt, m)
            else:
                texto = _chamar_ollama(config, chave, modelo, system_prompt, user_prompt, m)
            break
        except Exception as e:
            transitorio = (
                "503" in str(e) or "UNAVAILABLE" in str(e)
                or isinstance(e, (requests.ConnectionError, requests.Timeout))
            )
            if transitorio and tentativa < MAX_RETRIES:
                print(f"[!] Falha transitória. Aguardando 5s para a tentativa {tentativa + 1}/{MAX_RETRIES}...")
                time.sleep(5)
                continue
            m["erro"] = str(e)[:200]
            print(f"[ERRO] Falha ao comunicar com a API ({provedor}): {e}")
            break

    m["tempo_total_s"] = round(time.perf_counter() - inicio, 2)
    if provedor != "ollama" and m["tokens_out"] not in ("", None) and m["tempo_total_s"] > 0:
        m["tokens_por_s"] = round(m["tokens_out"] / m["tempo_total_s"], 2)  # aproximado (inclui latência)
    return texto, m


# ----------------------------------------------------------------------------
# Métricas de qualidade
# ----------------------------------------------------------------------------
def _norm_endpoint(s):
    mt = re.search(r"\(([^)]+)\)", str(s))
    return (mt.group(1) if mt else str(s)).strip().lower()


def _chave_teste(t):
    return (
        _norm_endpoint(t.get("Source", "")),
        _norm_endpoint(t.get("Destination", "")),
        str(t.get("Protocol", "")).upper().strip(),
        str(t.get("Dst Port", "*")).strip(),
    )


def comparar_com_gabarito(gerados, gabarito):
    g = {_chave_teste(t): str(t.get("Expected", "")).lower() for t in gabarito}
    s = {_chave_teste(t): str(t.get("Expected", "")).lower() for t in gerados}
    comuns = set(g) & set(s)
    acertos = sum(1 for k in comuns if g[k] == s[k])
    # erro grave de segurança: o modelo disse "Allowed" onde o gabarito diz "Blocked"
    indevidos = sum(1 for k in comuns if s[k] == "allowed" and g[k] == "blocked")
    return {
        "n_gabarito": len(g),
        "n_gerados": len(s),
        "cobertura": round(len(comuns) / len(g), 3) if g else "",       # recall
        "precisao": round(len(comuns) / len(s), 3) if s else "",        # precision
        "acerto_expected": round(acertos / len(comuns), 3) if comuns else "",
        "permitidos_indevidos": indevidos,
    }


def analisar_script(script):
    info = {
        "usou_variaveis": bool(re.search(r"\$\{?[A-Za-z_]", script)),
        "n_regras_iptables": len(re.findall(r"^\s*iptables\s", script, flags=re.MULTILINE)),
        "sh_sintaxe_ok": "",
    }
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as tmp:
            tmp.write(script)
            caminho = tmp.name
        info["sh_sintaxe_ok"] = subprocess.run(["bash", "-n", caminho], capture_output=True).returncode == 0
        os.remove(caminho)
    except Exception:
        pass
    return info


def carregar_lista_json(caminho):
    if not caminho or not os.path.exists(caminho):
        return None
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, list) else None
    except Exception:
        return None


# ----------------------------------------------------------------------------
# Opção 1: gerar testes
# ----------------------------------------------------------------------------
def opcao_1_gerar_testes(config, chave, cenario, enunciado, testes_existentes, gabarito, base):
    system_prompt = f"""Você é um especialista em cibersegurança e autor de testes automatizados de firewall.
Sua missão é analisar o cenário de rede (JSON) e o enunciado da atividade para gerar uma lista completa de testes no formato esperado pelo programa 'firewalltester'.

FORMATO OBRIGATÓRIO DE SAÍDA:
Sua resposta DEVE ser EXCLUSIVAMENTE um JSON válido (uma lista de objetos), no seguinte formato exato de exemplo:
{json.dumps(FIREWALL_TESTER_SCHEMA_EXAMPLE, indent=2)}

Regras para os campos do JSON:
- '#': número sequencial do teste como string ("1", "2", ...).
- 'Container ID': pode usar string genérica ou 'c053afc938b0'.
- 'Source': Nome do host e IP ex: 'Host-1 (10.1.0.1)'.
- 'Destination': Nome do host/firewall e IP ex: 'Host-3 (172.16.2.3)'.
- 'Protocol': 'TCP' ou 'UDP' ou 'ICMP'.
- 'Src Port': '*'.
- 'Dst Port': Porta de destino ex: '80', '443', '22'.
- 'Expected': 'Allowed' para tráfego permitido pelo enunciado, ou 'Blocked' para negado.
- 'Result': sempre 'Pending'.
- 'Flow': 'Sent/Received' se Expected=Allowed, ou 'Sent' se Expected=Blocked.
- 'Data': string '{{}}'.
- 'src_hostname_only': Apenas o nome do host ex: 'Host-1'.

NÃO inclua nenhuma explicação de texto fora do bloco JSON.
"""
    user_prompt = f"""
CENÁRIO DE REDE (JSON):
{cenario}

REQUISITOS / ENUNCIADO:
{enunciado}

TESTES EXISTENTES (Para referência/evitar duplicatas):
{testes_existentes}
"""
    texto, m = chamar_ia(config, chave, system_prompt, user_prompt)
    linha = {**base, **m, "json_valido": False}
    if texto is None:
        escrever_linha_csv(linha)
        return

    os.makedirs(SAIDAS_DIR, exist_ok=True)
    nome_saida = caminho_saida("teste", chave, "json")
    texto_limpo = texto.replace("```json", "").replace("```", "").strip()
    try:
        dados = json.loads(texto_limpo)
        with open(nome_saida, "w", encoding="utf-8") as f:
            json.dump(dados, f, indent=4, ensure_ascii=False)
        print(f"\n[SUCESSO] Testes salvos em '{nome_saida}'  (run_id: {base['run_id']})")
        linha["json_valido"] = True
        if isinstance(dados, list):
            linha["schema_ok"] = all(isinstance(t, dict) and SCHEMA_OBRIGATORIO <= set(t) for t in dados)
            linha["n_gerados"] = len(dados)
            if gabarito:
                linha.update(comparar_com_gabarito(dados, gabarito))
        else:
            linha["schema_ok"] = False
    except Exception as e:
        print(f"\n[AVISO] A IA não retornou um JSON válido ({e}). Resposta bruta salva em '{nome_saida}'.")
        with open(nome_saida, "w", encoding="utf-8") as f:
            f.write(texto)
    linha["arquivo_saida"] = nome_saida
    escrever_linha_csv(linha)
    return nome_saida if linha.get("schema_ok") else None


# ----------------------------------------------------------------------------
# Opção 2: avaliar regras
# ----------------------------------------------------------------------------
def opcao_2_avaliar_regras(config, chave, cenario, enunciado, regras_sh, sub_opcao, base):
    system_prompt = """Você é um professor e auditor de firewall de cibersegurança.
Sua tarefa é avaliar as regras de firewall enviadas pelo aluno (.sh) comparando-as com o Enunciado da atividade e a Topologia da Rede.

Caso o campo de 'REGRAS DE FIREWALL IMPLEMENTADAS PELO ALUNO' esteja 'Não fornecido/Vazio', atribua 0% e explique que o aluno não enviou regras.

Você deve responder exatamente na seguinte estrutura de tópicos:
1. PORCENTAGEM DE ATENDIMENTO: [Calcule de 0% a 100% o quanto as regras atuais atendem aos requisitos].
2. ANÁLISE DETALHADA: Liste o que está correto e o que está faltando/incorreto em relação ao enunciado.
"""
    if sub_opcao == "a":
        system_prompt += "\n3. SUGESTÕES DE MELHORIA: Apenas explique textualmente quais regras ou situações faltam ser tratadas (NÃO forneça o código script pronto em .sh)."
    else:
        system_prompt += """\n3. SUGESTÕES DE MELHORIA: Explique textualmente o que deve ser feito.
4. SCRIPT RECOMENDADO (.SH): OBRIGATORIAMENTE gere um bloco de código shellscript (.sh) completo e funcional para atender integralmente ao ENUNCIADO e ao CENÁRIO DE REDE. Se o aluno não tiver fornecido nenhum script, CRIE O SCRIPT COMPLETO DO ZERO com base exclusivamente no ENUNCIADO.

REGRA CRÍTICA PARA O SCRIPT (.SH):
- NUNCA utilize variáveis no script! (Proibido usar $IPT, $IF_WAN, $HOST1, $LAN1, etc.).
- Todos os comandos DEVEM ser escritos de forma crua e direta (literal).
- Exemplo OBRIGATÓRIO de formato das regras:
  Substitua: $IPT -A FORWARD -s $HOST1 -d $HOST3 -p tcp --dport 443 -j ACCEPT
  Por: iptables -A FORWARD -s 10.1.0.1 -d 172.16.2.3 -p tcp --dport 443 -j ACCEPT
  Escreva todos os IPs, máscaras, portas, interfaces de rede (eth0, eth1, eth2, etc.) e o próprio comando 'iptables' diretamente na linha de código."""

    user_prompt = f"""
CENÁRIO DE REDE:
{cenario}

ENUNCIADO DA ATIVIDADE:
{enunciado}

REGRAS DE FIREWALL IMPLEMENTADAS PELO ALUNO (.sh):
{regras_sh}
"""
    texto, m = chamar_ia(config, chave, system_prompt, user_prompt)
    linha = {**base, **m, "script_gerado": False}
    if texto is None:
        escrever_linha_csv(linha)
        return

    print("\n" + "=" * 50)
    print("AVALIAÇÃO DA IA SOBRE AS REGRAS DO FIREWALL")
    print("=" * 50)
    print(texto)
    print("=" * 50)

    os.makedirs(SAIDAS_DIR, exist_ok=True)
    arq_txt = caminho_saida("avaliacao", chave, "txt")
    with open(arq_txt, "w", encoding="utf-8") as f:
        f.write(texto)
    linha["arquivo_saida"] = arq_txt

    pct = re.search(r"PORCENTAGEM[^\d]{0,60}(\d{1,3})\s*%", texto, flags=re.IGNORECASE)
    if pct:
        linha["percentual_ia"] = int(pct.group(1))

    if sub_opcao == "b":
        mt = re.search(r"```(?:bash|sh)\n(.*?)```", texto, re.DOTALL)
        if mt:
            script = mt.group(1)
            nome_sh = caminho_saida("regras", chave, "sh")
            with open(nome_sh, "w", encoding="utf-8") as f:
                f.write(script)
            os.chmod(nome_sh, 0o755)
            print(f"\n[SUCESSO] Script salvo em '{nome_sh}' (run_id: {base['run_id']})")
            linha["script_gerado"] = True
            linha.update(analisar_script(script))
            linha["arquivo_saida"] = nome_sh
    escrever_linha_csv(linha)


# ----------------------------------------------------------------------------
# Registrar resultado real (firewalltester no GNS3) numa execução já feita
# ----------------------------------------------------------------------------
def registrar_resultado(run_id, caminho_resultados, nota):
    dados = carregar_lista_json(caminho_resultados)
    if dados is None:
        print("[ERRO] Arquivo de resultados inválido (esperava uma lista JSON).")
        return
    resultados = [str(t.get("Result", "")).strip().lower() for t in dados]
    total = len(resultados)
    ok = sum(1 for r in resultados if r in RESULT_PASS)
    falhas = sum(1 for r in resultados if r in RESULT_FAIL)
    pendentes = total - ok - falhas
    if pendentes:
        print(f"[AVISO] {pendentes} teste(s) com Result fora de {sorted(RESULT_PASS | RESULT_FAIL)} "
              f"(ex.: 'Pending'). Ajuste RESULT_PASS/RESULT_FAIL se necessário.")
    campos = {
        "testes_total": total,
        "testes_pass": ok,
        "taxa_aprovacao_real": round(ok / total, 3) if total else "",
    }
    if nota is not None:
        campos["nota_humana"] = nota
    if atualizar_linha_csv(run_id, campos):
        print(f"[SUCESSO] {run_id}: {ok}/{total} testes aprovados ({campos['taxa_aprovacao_real']}).")


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="Avaliador de Firewall com IA + métricas em CSV")
    p.add_argument("--cenario", help="JSON do cenário de rede")
    p.add_argument("--enunciado", help="TXT do enunciado")
    p.add_argument("--regras", help=".sh com as regras do aluno (opcional)")
    p.add_argument("--testes", help="JSON de testes pré-existentes (opcional)")
    p.add_argument("--gabarito", help="JSON de testes de referência (opção 1) para calcular acerto")
    p.add_argument("--config", default="config.json")
    p.add_argument("--modelo", help="chave do modelo, lista separada por vírgula, ou 'todos'")
    p.add_argument("--opcao", choices=["1", "2"])
    p.add_argument("--sub", choices=["a", "b"], help="sub-opção da opção 2")
    p.add_argument("--repeticoes", type=int, default=1, help="repete cada execução N vezes (mede consistência)")
    p.add_argument("--registrar", metavar="RUN_ID", help="atualiza o CSV com o resultado real do firewalltester")
    p.add_argument("--resultados", help="JSON de resultados do firewalltester (com --registrar)")
    p.add_argument("--nota", type=float, help="nota humana opcional, ex.: 0-10 (com --registrar)")
    args = p.parse_args()

    if args.registrar:
        if not args.resultados:
            p.error("--registrar exige --resultados")
        registrar_resultado(args.registrar, args.resultados, args.nota)
        return

    if not args.cenario or not args.enunciado:
        p.error("--cenario e --enunciado são obrigatórios")

    carregar_env()  # carrega as chaves do arquivo .env, se existir
    config = carregar_configuracao(args.config)
    cenario_txt = ler_arquivo_opcional(args.cenario)
    enunciado_txt = ler_arquivo_opcional(args.enunciado)
    regras_txt = ler_arquivo_opcional(args.regras)
    testes_txt = ler_arquivo_opcional(args.testes)
    gabarito = carregar_lista_json(args.gabarito)

    modelos = list(config["modelos_disponiveis"].keys())

    if args.modelo:
        selecionados = modelos if args.modelo == "todos" else [x.strip() for x in args.modelo.split(",")]
    else:
        print("\n--- MODELOS DE IA DISPONÍVEIS ---")
        for idx, mod in enumerate(modelos, 1):
            print(f"{idx}. {mod} - {config['modelos_disponiveis'][mod]}")
        esc = input(f"\nEscolha o modelo [1-{len(modelos)}] (Padrão: 1): ").strip()
        if esc.isdigit() and 1 <= int(esc) <= len(modelos):
            selecionados = [modelos[int(esc) - 1]]
        else:
            selecionados = [config.get("modelo_padrao", modelos[0])]

    opcao = args.opcao
    if not opcao:
        print("\n--- MENU DE OPÇÕES ---")
        print("1. Sugerir testes de firewall (Gera arquivo JSON no formato firewalltester)")
        print("2. Verificar se as regras do aluno atendem ao enunciado (%)")
        opcao = input("\nEscolha a opção desejada (1 ou 2): ").strip()

    sub = args.sub
    if opcao == "2" and not sub:
        print("\n--- SUB-OPÇÕES DA AVALIAÇÃO DE REGRAS ---")
        print("a. Apenas texto explicativo com o percentual e pontos a melhorar")
        print("b. Texto explicativo + gerar novo arquivo .sh com as regras prontas")
        sub = input("\nEscolha a sub-opção (a ou b): ").strip().lower()
        if sub not in ("a", "b"):
            sub = "a"

    if opcao not in ("1", "2"):
        print("[ERRO] Opção inválida!")
        sys.exit(1)

    for rep in range(1, args.repeticoes + 1):
        for chave in selecionados:
            print(f"\n##### {chave} | repetição {rep}/{args.repeticoes} #####")
            base = {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "run_id": novo_run_id(),
                "prompt_version": PROMPT_VERSION,
                "repeticao": rep,
                "modelo": chave,
                "opcao": opcao,
                "sub_opcao": sub if opcao == "2" else "",
                "cenario": os.path.basename(args.cenario),
                "enunciado": os.path.basename(args.enunciado),
            }
            if opcao == "1":
                opcao_1_gerar_testes(config, chave, cenario_txt, enunciado_txt, testes_txt, gabarito, base)
            else:
                opcao_2_avaliar_regras(config, chave, cenario_txt, enunciado_txt, regras_txt, sub, base)

    print(f"\n[OK] Métricas registradas em '{CSV_PATH}'.")


if __name__ == "__main__":
    main()