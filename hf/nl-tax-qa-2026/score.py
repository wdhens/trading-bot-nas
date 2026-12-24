#!/usr/bin/env python3
"""Score a model on qa.jsonl. Usage: python score.py predictions.jsonl  (lines: {"id": "...", "answer": "..."}).
Exact match after removing spaces, the euro sign, dots used as thousands separators and a trailing percent sign
(so "€ 78.426" = "78426" and "37,56%" = "37,56")."""
import json, re, sys

def norm(s):
    s = str(s).lower().replace("€", "").replace("%", "").replace(" ", "").replace("\u00a0", "")
    s = re.sub(r"(?<=\d)\.(?=\d{3}(\D|$))", "", s)
    return s.strip(".")

gold = {}
for line in open(__file__.rsplit("/", 1)[0] + "/qa.jsonl", encoding="utf-8"):
    r = json.loads(line); gold[r["id"]] = r["answer"]
pred = {}
for line in open(sys.argv[1], encoding="utf-8"):
    r = json.loads(line); pred[r["id"]] = r["answer"]
ok = sum(1 for k, v in gold.items() if k in pred and norm(pred[k]) == norm(v))
print(f"{ok}/{len(gold)} correct ({100*ok/len(gold):.1f}%)")
