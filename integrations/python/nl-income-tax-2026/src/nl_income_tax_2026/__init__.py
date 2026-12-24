"""Exact figures from the Dutch income tax act (Wet inkomstenbelasting 2001), tax year 2026.

A free sample: 40 parameters with article numbers and the bracket tables of art. 2.10 (box 1) and art. 2.12
(box 2). Source: wetten.overheid.nl (law version 2026-02-21). Informational only, not tax advice."""
import json
import os

__version__ = "0.1.0"
SOURCE = "Source: wetten.overheid.nl"

with open(os.path.join(os.path.dirname(__file__), "data.json"), encoding="utf-8") as _fh:
    _DATA = json.load(_fh)


def meta():
    """Dataset description: law, version, tax year, source and disclaimer."""
    return dict(_DATA["meta"])


def parameters(article=None):
    """All sample parameters (dicts with article, parameter, value, condition), optionally for one article."""
    rows = _DATA["parameters"]
    return [dict(r) for r in rows if article is None or r["article"] == str(article)]


def find(text):
    """Parameters whose description or condition contains the text (case-insensitive, Dutch)."""
    t = text.lower()
    return [dict(r) for r in _DATA["parameters"] if t in (r["parameter"] + " " + r["condition"]).lower()]


def table(article):
    """The bracket table of an article ('2.10' or '2.12') as rows of strings, as printed in the law."""
    for t in _DATA["tables"]:
        if t["article"] == str(article):
            return [list(r) for r in t["rows"]]
    raise KeyError("no table for article %s in this sample" % article)


def box1_tax(income):
    """Tax by the table of art. 2.10 on taxable income from work and home, in euros (float).

    This is only the amount of the table: it leaves out the premiums for national insurance and every tax credit
    (heffingskorting), so it is not what a person pays. Brackets as in the 2026 table: up to 38.883 at 8,10%;
    38.883 to 78.426: 3.149 plus 37,56% of the part above 38.883; above 78.426: 18.001 plus 49,50% of the part above 78.426."""
    if income < 0:
        raise ValueError("income must not be negative")
    if income <= 38883:
        return round(income * 0.081, 2)
    if income <= 78426:
        return round(3149 + (income - 38883) * 0.3756, 2)
    return round(18001 + (income - 78426) * 0.495, 2)
