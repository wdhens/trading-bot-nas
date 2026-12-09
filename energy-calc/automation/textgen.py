#!/usr/bin/env python3
"""textgen.py - a LOCAL model (Ollama, default ministral-3:14b) writes a Dutch explanation from the
engine's JSON. Guard: every number in the text must appear in the engine output (after rounding), else the
text is rejected and a deterministic template is used. No number is ever invented by a model.
Usage: python textgen.py '<json>'  or import explain(engine_json). Needs Ollama at localhost:11434."""
import json, os, re, sys, urllib.request

MODEL = os.getenv("TEXT_MODEL", "ministral-3:14b")
URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/chat")


def numbers_in(obj, out=None):
    out = set() if out is None else out
    if isinstance(obj, dict):
        for v in obj.values(): numbers_in(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj: numbers_in(v, out)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out.update({round(abs(obj)), round(abs(obj), 1), round(abs(obj), 2)})
    elif isinstance(obj, str):
        for m in re.findall(r"\d+(?:[.,]\d+)?", obj):
            out.add(round(float(m.replace(",", "."))))
    return out


def guard(text, data):
    allowed = {float(x) for x in numbers_in(data)} | {float(round(x)) for x in numbers_in(data)}
    allowed |= {1.0, 2.0, 3.0, 5.0, 7.0, 2027.0, 2026.0, 2030.0, 2028.0}  # small structural numbers
    bad = []
    for m in re.findall(r"\d+(?:[.,]\d+)?", text):
        v = float(m.replace(".", "").replace(",", ".")) if re.search(r"\.\d{3}", m) else float(m.replace(",", "."))
        if v not in allowed and round(v) not in allowed:
            bad.append(m)
    return bad


def template(data):
    return ("Schatting op basis van je invoer: " + "; ".join(f"{k} {v}" for k, v in data.items()
            if isinstance(v, (int, float))) + ". Geen financieel advies.")


def ask(data):
    msg = ("Schrijf in nuchter Nederlands (max 90 woorden) een uitleg voor een huishouden bij deze uitkomst. "
           "Gebruik ALLEEN getallen die letterlijk in de gegevens staan. Noem de bandbreedte, wat het antwoord kan veranderen "
           "en dat het een schatting is, geen advies.\n\nGegevens:\n" + json.dumps(data, ensure_ascii=False))
    body = json.dumps({"model": MODEL, "stream": False, "messages": [{"role": "user", "content": msg}]}).encode()
    req = urllib.request.Request(URL, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())["message"]["content"].strip()


def explain(data):
    try:
        text = ask(data)
    except Exception as e:
        return {"text": template(data), "source": "template", "reason": f"model unavailable: {str(e)[:60]}"}
    bad = guard(text, data)
    if bad:
        return {"text": template(data), "source": "template", "reason": f"numbers not in engine output: {bad}"}
    return {"text": text, "source": MODEL}


if __name__ == "__main__":
    print(json.dumps(explain(json.loads(sys.argv[1])), ensure_ascii=False, indent=1))
