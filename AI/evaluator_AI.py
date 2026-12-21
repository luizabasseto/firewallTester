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

PROMPT_VERSION = "v2"  # change it when the prompts change, to compare runs from different versions
CSV_PATH = "run_metrics.csv"
OUTPUT_DIR = "outputs"
MAX_RETRIES = 3

RESULT_PASS = {"pass", "passed", "ok", "success"}
RESULT_FAIL = {"fail", "failed", "error"}

MODEL_MAP = {
    "claude-opus-5-5": "claude-opus-5-5",
    "claude-3-7-sonnet": "claude-3-7-sonnet-20250219",
    "claude-3-5-sonnet": "claude-3-5-sonnet-20241022",
    "gemini-2.5-flash": "gemini-2.5-flash",
    "gemini-3.8-flash": "gemini-3.8-flash",
}

FIELDS = [
    # identification and parameters
    "timestamp", "run_id", "prompt_version", "repetition", "model", "provider", "api_model",
    "option", "sub_option", "scenario", "statement", "temperature", "num_ctx", "max_tokens",
    # performance
    "total_time_s", "generation_time_s", "load_s", "tokens_in", "tokens_out", "tokens_per_s",
    "attempts", "error",
    # quality - option 1 (comparison with the answer key)
    "valid_json", "schema_ok", "n_generated", "n_answer_key", "coverage", "precision",
    "expected_accuracy", "wrongly_allowed",
    # quality - option 2
    "ai_percentage", "script_generated", "sh_syntax_ok", "used_variables", "n_iptables_rules",
    # ground truth (filled in later with --register)
    "tests_total", "tests_passed", "real_pass_rate", "human_score",
    "output_file",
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
REQUIRED_SCHEMA = {"Source", "Destination", "Protocol", "Dst Port", "Expected"}
NOT_PROVIDED = "Not provided/Empty."

def load_config(config_path="config.json"):
    if not os.path.exists(config_path):
        print(f"[ERROR] Configuration file '{config_path}' not found.")
        sys.exit(1)
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def read_optional_file(path):
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    return NOT_PROVIDED


def load_env(path=".env"):
    """Reads a .env file (KEY=value) into os.environ, without overwriting existing values."""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):]
            name, value = line.split("=", 1)
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(name.strip(), value)


ENV_KEYS = {
    "anthropic": ["ANTHROPIC_API_KEY"],
    "google": ["GOOGLE_API_KEY", "GEMINI_API_KEY"],
}


def get_api_key(config, provider):
    for name in ENV_KEYS.get(provider, []):
        if os.environ.get(name):
            return os.environ[name]
    key = config.get("api_keys", {}).get(provider, "")
    if key and not key.startswith("YOUR_KEY"):
        return key
    raise ValueError(f"API key for provider '{provider}' not found "
                     f"(set {ENV_KEYS[provider][0]} in .env).")


def model_provider(model_key):
    if model_key.startswith("claude"):
        return "anthropic"
    if model_key.startswith("gemini"):
        return "google"
    return "ollama"  # any other name (gpt-oss:120b, qwen3.5:9b, ...) goes to the Ollama server


def new_run_id():
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


def output_path(kind, model_key, extension):
    model = re.sub(r"[^A-Za-z0-9.\-]+", "-", model_key).strip("-")
    date = datetime.now().strftime("%d-%m-%y")
    base = os.path.join(OUTPUT_DIR, f"{kind}_{date}_{model}")
    path = f"{base}.{extension}"
    n = 2
    while os.path.exists(path):
        path = f"{base}_{n}.{extension}"
        n += 1
    return path


# CSV
def write_csv_row(row):
    exists = os.path.exists(CSV_PATH)
    if exists:
        with open(CSV_PATH, newline="", encoding="utf-8") as f:
            header = next(csv.reader(f), [])
        if header != FIELDS:  # schema changed: keep the old file
            os.rename(CSV_PATH, f"{CSV_PATH}.bak-{int(time.time())}")
            exists = False
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        if not exists:
            writer.writeheader()
        writer.writerow(row)


def update_csv_row(run_id, new_fields):
    if not os.path.exists(CSV_PATH):
        print(f"[ERROR] '{CSV_PATH}' does not exist.")
        return False
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    found = False
    for row in rows:
        if row["run_id"] == run_id:
            row.update(new_fields)
            found = True
    if not found:
        print(f"[ERROR] run_id '{run_id}' not found in the CSV.")
        return False
    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return True

def _call_anthropic(config, model, system_prompt, user_prompt, m):
    from anthropic import Anthropic

    client = Anthropic(api_key=get_api_key(config, "anthropic"))
    r = client.messages.create(
        model=model,
        max_tokens=m["max_tokens"],
        system=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
    )
    text = "".join(b.text for b in r.content if getattr(b, "type", None) == "text")
    m["tokens_in"] = getattr(r.usage, "input_tokens", "")
    m["tokens_out"] = getattr(r.usage, "output_tokens", "")
    return text or str(r.content)


def _call_google(config, model, system_prompt, user_prompt, m):
    from google import genai

    client = genai.Client(api_key=get_api_key(config, "google"))
    r = client.models.generate_content(
        model=model,
        contents=user_prompt,
        config={"system_instruction": system_prompt, "temperature": m["temperature"]},
    )
    usage = getattr(r, "usage_metadata", None)
    if usage:
        m["tokens_in"] = getattr(usage, "prompt_token_count", "")
        m["tokens_out"] = getattr(usage, "candidates_token_count", "")
    return r.text


def _call_ollama(config, model_key, model, system_prompt, user_prompt, m):
    ocfg = config.get("ollama", {})
    base_url = ocfg.get("base_url", "http://localhost:11434").rstrip("/")
    timeout = ocfg.get("timeout_s", 1800)
    payload = {
        "model": model,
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
    think = ocfg.get("think", {}).get(model_key)
    if think is not None:
        payload["think"] = think

    r = requests.post(f"{base_url}/api/chat", json=payload, timeout=timeout)
    # a model without "think" support returns 400: retry without this parameter
    if r.status_code == 400 and "think" in payload and "think" in r.text.lower():
        print("[!] This model does not support 'think'; retrying without this parameter.")
        payload.pop("think")
        r = requests.post(f"{base_url}/api/chat", json=payload, timeout=timeout)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")  # actual reason returned by Ollama
    data = r.json()

    ns = 1e9
    m["tokens_in"] = data.get("prompt_eval_count", "")
    m["tokens_out"] = data.get("eval_count", "")
    if data.get("eval_duration"):
        m["generation_time_s"] = round(data["eval_duration"] / ns, 2)
        if data.get("eval_count"):
            m["tokens_per_s"] = round(data["eval_count"] / (data["eval_duration"] / ns), 2)
    if data.get("load_duration") is not None:
        m["load_s"] = round(data["load_duration"] / ns, 2)  # high = the model was "cold"

    text = data.get("message", {}).get("content", "")
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def call_ai(config, model_key, system_prompt, user_prompt):
    """Returns (text|None, metrics). Does not exit on error, to allow batch benchmarking."""
    provider = model_provider(model_key)
    model = MODEL_MAP.get(model_key, model_key)
    ocfg = config.get("ollama", {})
    m = {
        "provider": provider,
        "api_model": model,
        "temperature": "default" if provider == "anthropic" else config.get("temperature", 0.1),
        "num_ctx": ocfg.get("num_ctx", 32768) if provider == "ollama" else "",
        "max_tokens": config.get("max_tokens", 8192),
        "tokens_in": "", "tokens_out": "", "generation_time_s": "", "load_s": "",
        "tokens_per_s": "", "attempts": 0, "error": "",
    }
    print(f"[*] Processing request with model {model} ({provider.upper()})...")

    text = None
    start = time.perf_counter()
    for attempt in range(1, MAX_RETRIES + 1):
        m["attempts"] = attempt
        try:
            if provider == "anthropic":
                text = _call_anthropic(config, model, system_prompt, user_prompt, m)
            elif provider == "google":
                text = _call_google(config, model, system_prompt, user_prompt, m)
            else:
                text = _call_ollama(config, model_key, model, system_prompt, user_prompt, m)
            break
        except Exception as e:
            transient = (
                "503" in str(e) or "UNAVAILABLE" in str(e)
                or isinstance(e, (requests.ConnectionError, requests.Timeout))
            )
            if transient and attempt < MAX_RETRIES:
                print(f"[!] Transient failure. Waiting 5s for attempt {attempt + 1}/{MAX_RETRIES}...")
                time.sleep(5)
                continue
            m["error"] = str(e)[:200]
            print(f"[ERROR] Failed to communicate with the API ({provider}): {e}")
            break

    m["total_time_s"] = round(time.perf_counter() - start, 2)
    if provider != "ollama" and m["tokens_out"] not in ("", None) and m["total_time_s"] > 0:
        m["tokens_per_s"] = round(m["tokens_out"] / m["total_time_s"], 2)  # approximate (includes latency)
    return text, m

def _normalize_endpoint(value):
    match = re.search(r"\(([^)]+)\)", str(value))
    return (match.group(1) if match else str(value)).strip().lower()


def _test_key(test):
    return (
        _normalize_endpoint(test.get("Source", "")),
        _normalize_endpoint(test.get("Destination", "")),
        str(test.get("Protocol", "")).upper().strip(),
        str(test.get("Dst Port", "*")).strip(),
    )


def compare_with_answer_key(generated, answer_key):
    key = {_test_key(t): str(t.get("Expected", "")).lower() for t in answer_key}
    gen = {_test_key(t): str(t.get("Expected", "")).lower() for t in generated}
    common = set(key) & set(gen)
    hits = sum(1 for k in common if key[k] == gen[k])
    wrongly_allowed = sum(1 for k in common if gen[k] == "allowed" and key[k] == "blocked")
    return {
        "n_answer_key": len(key),
        "n_generated": len(gen),
        "coverage": round(len(common) / len(key), 3) if key else "",      # recall
        "precision": round(len(common) / len(gen), 3) if gen else "",
        "expected_accuracy": round(hits / len(common), 3) if common else "",
        "wrongly_allowed": wrongly_allowed,
    }


def analyze_script(script):
    info = {
        "used_variables": bool(re.search(r"\$\{?[A-Za-z_]", script)),
        "n_iptables_rules": len(re.findall(r"^\s*iptables\s", script, flags=re.MULTILINE)),
        "sh_syntax_ok": "",
    }
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as tmp:
            tmp.write(script)
            path = tmp.name
        info["sh_syntax_ok"] = subprocess.run(["bash", "-n", path], capture_output=True).returncode == 0
        os.remove(path)
    except Exception:
        pass
    return info


def load_json_list(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else None
    except Exception:
        return None


# ----------------------------------------------------------------------------
# Option 1: generate tests
# ----------------------------------------------------------------------------
def generate_tests_option(config, model_key, scenario, statement, existing_tests, answer_key, base):
    system_prompt = f"""You are a cybersecurity expert and an author of automated firewall tests.
Your mission is to analyze the network scenario (JSON) and the activity statement to generate a complete list of tests in the format expected by the 'firewalltester' program.

MANDATORY OUTPUT FORMAT:
Your answer MUST be EXCLUSIVELY a valid JSON (a list of objects), in exactly the following example format:
{json.dumps(FIREWALL_TESTER_SCHEMA_EXAMPLE, indent=2)}

Rules for the JSON fields:
- '#': sequential test number as a string ("1", "2", ...).
- 'Container ID': you may use a generic string or 'c053afc938b0'.
- 'Source': host name and IP, e.g. 'Host-1 (10.1.0.1)'.
- 'Destination': host/firewall name and IP, e.g. 'Host-3 (172.16.2.3)'.
- 'Protocol': 'TCP', 'UDP' or 'ICMP'.
- 'Src Port': '*'.
- 'Dst Port': destination port, e.g. '80', '443', '22'.
- 'Expected': 'Allowed' for traffic permitted by the statement, or 'Blocked' for denied traffic.
- 'Result': always 'Pending'.
- 'Flow': 'Sent/Received' if Expected=Allowed, or 'Sent' if Expected=Blocked.
- 'Data': string '{{}}'.
- 'src_hostname_only': only the host name, e.g. 'Host-1'.

Use ONLY host names and IPs that exist in the scenario; the values in the example are just placeholders.
Do NOT include any explanatory text outside the JSON block.
"""
    user_prompt = f"""
NETWORK SCENARIO (JSON):
{scenario}

REQUIREMENTS / STATEMENT:
{statement}

EXISTING TESTS (for reference/to avoid duplicates):
{existing_tests}
"""
    text, m = call_ai(config, model_key, system_prompt, user_prompt)
    row = {**base, **m, "valid_json": False}
    if text is None:
        write_csv_row(row)
        return None

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out_file = output_path("test", model_key, "json")
    clean_text = text.replace("```json", "").replace("```", "").strip()
    try:
        data = json.loads(clean_text)
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        print(f"\n[SUCCESS] Tests saved to '{out_file}'  (run_id: {base['run_id']})")
        row["valid_json"] = True
        if isinstance(data, list):
            row["schema_ok"] = all(isinstance(t, dict) and REQUIRED_SCHEMA <= set(t) for t in data)
            row["n_generated"] = len(data)
            if answer_key:
                row.update(compare_with_answer_key(data, answer_key))
        else:
            row["schema_ok"] = False
    except Exception as e:
        print(f"\n[WARNING] The AI did not return valid JSON ({e}). Raw answer saved to '{out_file}'.")
        with open(out_file, "w", encoding="utf-8") as f:
            f.write(text)
    row["output_file"] = out_file
    write_csv_row(row)
    return out_file if row.get("schema_ok") else None


# ----------------------------------------------------------------------------
# Option 2: evaluate rules
# ----------------------------------------------------------------------------
def evaluate_rules_option(config, model_key, scenario, statement, rules_sh, sub_option, base):
    system_prompt = """You are a cybersecurity firewall teacher and auditor.
Your task is to evaluate the firewall rules sent by the student (.sh) by comparing them with the activity statement and the network topology.

If the 'FIREWALL RULES IMPLEMENTED BY THE STUDENT' field is 'Not provided/Empty.', give 0% and explain that the student sent no rules.

You must answer exactly with the following topic structure:
1. COMPLIANCE PERCENTAGE: [Calculate from 0% to 100% how much the current rules meet the requirements].
2. DETAILED ANALYSIS: List what is correct and what is missing/incorrect compared with the statement.
"""
    if sub_option == "a":
        system_prompt += "\n3. IMPROVEMENT SUGGESTIONS: Only explain in text which rules or situations still need to be handled (do NOT provide a ready-made .sh script)."
    else:
        system_prompt += """\n3. IMPROVEMENT SUGGESTIONS: Explain in text what should be done.
4. RECOMMENDED SCRIPT (.SH): You MUST generate a complete and working shell script (.sh) code block that fully satisfies the STATEMENT and the NETWORK SCENARIO. If the student provided no script, CREATE THE COMPLETE SCRIPT FROM SCRATCH based exclusively on the STATEMENT.

CRITICAL RULE FOR THE SCRIPT (.SH):
- NEVER use variables in the script! ($IPT, $IF_WAN, $HOST1, $LAN1, etc. are forbidden).
- All commands MUST be written in raw, direct (literal) form.
- MANDATORY rule format example:
  Replace: $IPT -A FORWARD -s $HOST1 -d $HOST3 -p tcp --dport 443 -j ACCEPT
  With: iptables -A FORWARD -s 10.1.0.1 -d 172.16.2.3 -p tcp --dport 443 -j ACCEPT
  Write all IPs, masks, ports, network interfaces (eth0, eth1, eth2, etc.) and the 'iptables' command itself directly on the line of code."""

    user_prompt = f"""
NETWORK SCENARIO:
{scenario}

ACTIVITY STATEMENT:
{statement}

FIREWALL RULES IMPLEMENTED BY THE STUDENT (.sh):
{rules_sh}
"""
    text, m = call_ai(config, model_key, system_prompt, user_prompt)
    row = {**base, **m, "script_generated": False}
    if text is None:
        write_csv_row(row)
        return

    print("\n" + "=" * 50)
    print("AI EVALUATION OF THE FIREWALL RULES")
    print("=" * 50)
    print(text)
    print("=" * 50)

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    txt_file = output_path("evaluation", model_key, "txt")
    with open(txt_file, "w", encoding="utf-8") as f:
        f.write(text)
    row["output_file"] = txt_file

    percentage = re.search(r"PERCENTAGE[^\d]{0,60}(\d{1,3})\s*%", text, flags=re.IGNORECASE)
    if percentage:
        row["ai_percentage"] = int(percentage.group(1))

    if sub_option == "b":
        match = re.search(r"```(?:bash|sh)\n(.*?)```", text, re.DOTALL)
        if match:
            script = match.group(1)
            sh_file = output_path("rules", model_key, "sh")
            with open(sh_file, "w", encoding="utf-8") as f:
                f.write(script)
            os.chmod(sh_file, 0o755)
            print(f"\n[SUCCESS] Script saved to '{sh_file}' (run_id: {base['run_id']})")
            row["script_generated"] = True
            row.update(analyze_script(script))
            row["output_file"] = sh_file
    write_csv_row(row)


# ----------------------------------------------------------------------------
# Register the real result (firewalltester on GNS3) for a previous run
# ----------------------------------------------------------------------------
def register_result(run_id, results_path, score):
    data = load_json_list(results_path)
    if data is None:
        print("[ERROR] Invalid results file (expected a JSON list).")
        return
    results = [str(t.get("Result", "")).strip().lower() for t in data]
    total = len(results)
    passed = sum(1 for r in results if r in RESULT_PASS)
    failed = sum(1 for r in results if r in RESULT_FAIL)
    pending = total - passed - failed
    if pending:
        print(f"[WARNING] {pending} test(s) with Result outside {sorted(RESULT_PASS | RESULT_FAIL)} "
              f"(e.g. 'Pending'). Adjust RESULT_PASS/RESULT_FAIL if needed.")
    fields = {
        "tests_total": total,
        "tests_passed": passed,
        "real_pass_rate": round(passed / total, 3) if total else "",
    }
    if score is not None:
        fields["human_score"] = score
    if update_csv_row(run_id, fields):
        print(f"[SUCCESS] {run_id}: {passed}/{total} tests passed ({fields['real_pass_rate']}).")


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="Firewall evaluator with AI + CSV metrics")
    p.add_argument("--scenario", help="network scenario JSON")
    p.add_argument("--statement", help="activity statement TXT")
    p.add_argument("--rules", help=".sh with the student's rules (optional)")
    p.add_argument("--tests", help="JSON with existing tests (optional)")
    p.add_argument("--answer-key", help="reference tests JSON (option 1) to compute accuracy")
    p.add_argument("--config", default="config.json")
    p.add_argument("--model", help="model key, comma-separated list, or 'all'")
    p.add_argument("--option", choices=["1", "2"])
    p.add_argument("--sub", choices=["a", "b"], help="sub-option of option 2")
    p.add_argument("--repetitions", type=int, default=1, help="repeat each run N times (measures consistency)")
    p.add_argument("--register", metavar="RUN_ID", help="update the CSV with the real firewalltester result")
    p.add_argument("--results", help="firewalltester results JSON (with --register)")
    p.add_argument("--score", type=float, help="optional human score, e.g. 0-10 (with --register)")
    args = p.parse_args()

    if args.register:
        if not args.results:
            p.error("--register requires --results")
        register_result(args.register, args.results, args.score)
        return

    if not args.scenario or not args.statement:
        p.error("--scenario and --statement are required")

    load_env()  # loads the keys from the .env file, if it exists
    config = load_config(args.config)
    scenario_text = read_optional_file(args.scenario)
    statement_text = read_optional_file(args.statement)
    rules_text = read_optional_file(args.rules)
    tests_text = read_optional_file(args.tests)
    answer_key = load_json_list(args.answer_key)

    models = list(config["available_models"].keys())

    if args.model:
        selected = models if args.model == "all" else [x.strip() for x in args.model.split(",")]
    else:
        print("\n--- AVAILABLE AI MODELS ---")
        for idx, name in enumerate(models, 1):
            print(f"{idx}. {name} - {config['available_models'][name]}")
        choice = input(f"\nChoose the model [1-{len(models)}] (Default: 1): ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(models):
            selected = [models[int(choice) - 1]]
        else:
            selected = [config.get("default_model", models[0])]

    option = args.option
    if not option:
        print("\n--- OPTIONS MENU ---")
        print("1. Suggest firewall tests (generates a JSON file in the firewalltester format)")
        print("2. Check whether the student's rules satisfy the statement (%)")
        option = input("\nChoose an option (1 or 2): ").strip()

    sub = args.sub
    if option == "2" and not sub:
        print("\n--- RULE EVALUATION SUB-OPTIONS ---")
        print("a. Only explanatory text with the percentage and points to improve")
        print("b. Explanatory text + generate a new .sh file with the rules ready")
        sub = input("\nChoose the sub-option (a or b): ").strip().lower()
        if sub not in ("a", "b"):
            sub = "a"

    if option not in ("1", "2"):
        print("[ERROR] Invalid option!")
        sys.exit(1)

    for repetition in range(1, args.repetitions + 1):
        for model_key in selected:
            print(f"\n##### {model_key} | repetition {repetition}/{args.repetitions} #####")
            base = {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "run_id": new_run_id(),
                "prompt_version": PROMPT_VERSION,
                "repetition": repetition,
                "model": model_key,
                "option": option,
                "sub_option": sub if option == "2" else "",
                "scenario": os.path.basename(args.scenario),
                "statement": os.path.basename(args.statement),
            }
            if option == "1":
                generate_tests_option(config, model_key, scenario_text, statement_text,
                                      tests_text, answer_key, base)
            else:
                evaluate_rules_option(config, model_key, scenario_text, statement_text,
                                      rules_text, sub, base)

    print(f"\n[OK] Metrics saved to '{CSV_PATH}'.")


if __name__ == "__main__":
    main()
