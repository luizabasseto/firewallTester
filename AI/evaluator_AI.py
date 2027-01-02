import csv
import json
import os
import re
import time
import uuid
from datetime import datetime

import requests

PROMPT_VERSION = "v2" 
CSV_PATH = "run_metrics.csv"
OUTPUT_DIR = "outputs"
MAX_RETRIES = 3

RESULT_PASS = {"pass", "passed", "ok", "success"}
RESULT_FAIL = {"fail", "failed", "error"}

MODEL_MAP = {
    "claude-opus-5-5": "claude-opus-5-5",
    "claude-sonnet-5-6": "claude-sonnet-5-6",
    "gemini-2.5-flash": "gemini-2.5-flash",
    "gemini-3.8-flash": "gemini-3.8-flash",
}

FIELDS = [
    # identification and parameters
    "timestamp", "run_id", "prompt_version", "repetition", "model", "provider", "api_model",
    "option", "scenario", "statement", "temperature", "num_ctx", "max_tokens",
    # performance
    "total_time_s", "generation_time_s", "load_s", "tokens_in", "tokens_out", "tokens_per_s",
    "attempts", "error",
    # quality - option 1 (comparison with the answer key)
    "valid_json", "schema_ok", "n_generated", "n_answer_key", "coverage", "precision",
    "expected_accuracy", "wrongly_allowed",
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
        raise FileNotFoundError(f"Configuration file '{config_path}' not found.")
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def read_optional_file(path):
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    return NOT_PROVIDED


def _odt_text(path):
    """Extracts the text of an .odt file (a zip with content.xml), without extra libraries."""
    import xml.etree.ElementTree as ET
    import zipfile
    ns = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"

    def walk(node):
        out = node.text or ""
        for child in node:
            if child.tag == ns + "line-break":
                out += "\n"
            elif child.tag == ns + "tab":
                out += "\t"
            elif child.tag == ns + "s":
                out += " " * int(child.get(ns + "c", "1"))
            else:
                out += walk(child)
            out += child.tail or ""
        return out

    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("content.xml"))
    return "\n".join(walk(e) for e in root.iter() if e.tag in (ns + "p", ns + "h"))


def _pdf_text(path):
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise ImportError("Reading PDF files requires pypdf: pip install pypdf") from e
    text = "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    if not text.strip():
        raise ValueError("No text found in the PDF (it may be a scanned image). "
                         "Use a PDF with selectable text, or an .odt/.txt file.")
    return text


def read_statement(path):
    """Reads the activity statement from a .txt, .md, .pdf or .odt file."""
    extension = os.path.splitext(path)[1].lower()
    if extension == ".pdf":
        return _pdf_text(path)
    if extension == ".odt":
        return _odt_text(path)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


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


def slug(text):
    return re.sub(r"[^\w.\-]+", "-", str(text)).strip("-")

def output_path(kind, model_key, extension, statement, run_id):
    name = slug(os.path.splitext(os.path.basename(statement))[0])
    filename = f"{kind}_{name}_{slug(model_key)}_{run_id}.{extension}"
    return os.path.join(OUTPUT_DIR, filename)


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
    m["stop_reason"] = r.stop_reason 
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
        m["stop_reason"] = str(r.candidates[0].finish_reason)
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
    m["stop_reason"] = data.get("done_reason", "")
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
    protocol = str(test.get("Protocol", "")).upper().strip()
    # ICMP has no port: ignore it, because the AI may write 0, 1 or 80 there
    port = "" if protocol == "ICMP" else str(test.get("Dst Port", "*")).strip()
    return (
        _normalize_endpoint(test.get("Source", "")),
        _normalize_endpoint(test.get("Destination", "")),
        protocol,
        port,
    )


def describe_test(key):
    src, dst, protocol, port = key
    return f"{src} -> {dst}  {protocol}" + (f"/{port}" if port else "")

def compare_with_answer_key(generated, answer_key, out_file, info):
    """Compares generated tests with the answer key (both lists of firewalltester tests)."""
    key = {_test_key(t): str(t.get("Expected", "")).lower() for t in answer_key}
    gen = {_test_key(t): str(t.get("Expected", "")).lower() for t in generated}
    common = set(key) & set(gen)
    hits = sum(1 for k in common if key[k] == gen[k])
    wrongly_allowed = sorted(k for k in common if gen[k] == "allowed" and key[k] == "blocked")
    wrong_expected = sorted(k for k in common if key[k] != gen[k])
    compares = {
        "n_answer_key": len(key),
        "n_generated": len(gen),
        "coverage": round(len(common) / len(key), 3) if key else "",      # recall
        "precision": round(len(common) / len(gen), 3) if gen else "",
        "expected_accuracy": round(hits / len(common), 3) if common else "",
        "wrongly_allowed": len(wrongly_allowed),
        "missing": sorted(set(key) - set(gen)),
        "extra": sorted(set(gen) - set(key)),
        "wrong_expected": wrong_expected,
        "wrongly_allowed_tests": wrongly_allowed,
    }
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump({**info, **compares}, f, indent=4, ensure_ascii=False)
    return compares

def load_json_list(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else None
    except Exception:
        return None
    
def recover_tests(text):
    """Returns the complete test objects from a truncated JSON list."""
    start = text.find("[")
    if start == -1:
        return []
    decoder = json.JSONDecoder()
    tests, pos = [], start + 1
    while True:
        while pos < len(text) and text[pos] in " \t\r\n,":
            pos += 1
        try:
            obj, pos = decoder.raw_decode(text, pos)
        except ValueError:
            return tests
        tests.append(obj)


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
    comparison = None
    if text is None:
        write_csv_row(row)
        return None, None

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out_file = output_path("test", model_key, "json", base["statement"], base["run_id"])
    clean_text = text.replace("```json", "").replace("```", "").strip()
    try:
        data = json.loads(clean_text)
        row["valid_json"] = True
    except ValueError:
        data = recover_tests(clean_text)
        with open(os.path.splitext(out_file)[0] + "_raw.txt", "w", encoding="utf-8") as f:
            f.write(text)
        warning = (f"Invalid JSON: {len(data)} tests recovered "
                   f"(stop_reason: {m.get('stop_reason', '?')})")
        row["error"] = base["warning"] = warning
        print(f"\n[WARNING] {warning}")

    row["schema_ok"] = isinstance(data, list) and bool(data) and all(
        isinstance(t, dict) and REQUIRED_SCHEMA <= set(t) for t in data
    )
    if isinstance(data, list):
        row["n_generated"] = len(data)

    with open(out_file, "w", encoding="utf-8") as f:
        if data or row["valid_json"]:
            json.dump(data, f, indent=4, ensure_ascii=False)
        else:
            f.write(text)

    if answer_key and row.get("schema_ok"):
        compare_file = output_path("comparison", model_key, "json", base["statement"], base["run_id"])
        info = {
            "run_id": base["run_id"],
            "statement": base["statement"],
            "model": model_key,
            "test_file": os.path.basename(out_file),
        }
        comparison = compare_with_answer_key(data, answer_key, compare_file, info)
        row.update(comparison)

    row["output_file"] = out_file
    write_csv_row(row)
    return (out_file if row.get("schema_ok") else None), comparison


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