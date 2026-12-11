"""Discovery and conversion check for /v1/opportunity/cross-market (free calls only, plus an optional canary).

    python3 health_check.py [base_url]

Checks: /openapi.json lists the route; /llms.txt mentions it; an unpaid GET answers 402 with a valid x402 v2
PAYMENT-REQUIRED header carrying extensions.bazaar (input + output example); a bad query answers 402 before payment
(422 after a payment header); and, when a canary payment response is present (EXTENSION-RESPONSES header, base64
JSON), that it decodes. Exit code 0 = all OK."""
import base64
import json
import sys
import urllib.error
import urllib.request

ROUTE = "/v1/opportunity/cross-market"


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "xm-health-check/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, {k.upper(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.upper(): v for k, v in e.headers.items()}, e.read()


def check(base):
    res = []
    code, _, body = get(base + "/openapi.json")
    res.append(("openapi lists route", code == 200 and ROUTE in body.decode("utf-8", "replace")))
    code, _, body = get(base + "/llms.txt")
    res.append(("llms.txt mentions route", code == 200 and ROUTE in body.decode("utf-8", "replace")))
    code, hdr, body = get(base + ROUTE + "?mode=benchmark&region=NL")
    ok = code == 402 and "PAYMENT-REQUIRED" in hdr
    pr = json.loads(base64.b64decode(hdr["PAYMENT-REQUIRED"])) if ok else {}
    res.append(("402 is x402 v2", pr.get("x402Version") == 2 and bool(pr.get("accepts"))))
    res.append(("header keeps bazaar input", bool((((pr.get("extensions") or {}).get("bazaar") or {}).get("info") or {})
                                                   .get("input"))))
    # the header is slimmed under ~2.8 KB; the 402 body carries the full extension with output example and schema
    full = json.loads(body.decode("utf-8")) if ok else {}
    baz = (full.get("extensions") or {}).get("bazaar") or {}
    res.append(("body: bazaar output example + 2020-12 schema", bool(((baz.get("info") or {}).get("output") or {})
                                                                     .get("example")) and "2020-12" in str(
        (baz.get("schema") or {}).get("$schema"))))
    res.append(("header under 2800 bytes", len(hdr.get("PAYMENT-REQUIRED", "")) < 2800))
    if "EXTENSION-RESPONSES" in hdr:
        try:
            json.loads(base64.b64decode(hdr["EXTENSION-RESPONSES"]))
            res.append(("EXTENSION-RESPONSES decodes", True))
        except ValueError:
            res.append(("EXTENSION-RESPONSES decodes", False))
    code, _, _ = get(base + ROUTE + "?mode=mining&power_kw=-1")
    res.append(("bad query refused before payment", code == 402))
    return res


if __name__ == "__main__":
    base = (sys.argv[1] if len(sys.argv) > 1 else "https://strawberryking.synology.me").rstrip("/")
    rows = check(base)
    for name, ok in rows:
        print("{} {}".format("OK  " if ok else "FAIL", name))
    sys.exit(0 if all(ok for _, ok in rows) else 1)
