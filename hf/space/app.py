"""Agent Data Desk feed finder: free MCP tools that describe and preview our pay-per-call data feeds.
Paid answers are served by https://strawberryking.synology.me via x402 (USDC on Base); this Space never takes payments."""
import json, urllib.request
import gradio as gr

BASE = "https://strawberryking.synology.me"

def _get(path):
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "hf-space-feed-finder/1"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

def find_feeds(topic: str = "") -> str:
    """Search the catalog of pay-per-call data feeds for AI agents (EU/Dutch electricity prices, crypto derivatives,
    DeFi TVL/yields/Aave/stablecoins, CVE and package risk, ECB FX, signed point-in-time records).

    Args:
        topic: words to match in feed path, title or description, e.g. "electricity", "funding", "cve". Empty lists all.

    Returns:
        JSON list of matching feeds with path, url, price in USD and description.
    """
    feeds = _get("/v1/feeds")["endpoints"]
    words = [w for w in topic.lower().split() if w]
    hits = [f for f in feeds if all(w in (f["path"] + f["title"] + f["description"]).lower() for w in words)]
    out = [{"path": f["path"], "url": f["url"], "price_usd": f["price_usd"], "title": f["title"],
            "description": f["description"]} for f in hits[:25]]
    return json.dumps({"count": len(hits), "feeds": out, "payment": "x402 v2, USDC on Base; see how_to_pay"}, ensure_ascii=False)

def preview_feed(path: str) -> str:
    """Get a free sample answer for one feed, in the exact JSON shape the paid feed returns.

    Args:
        path: feed path from find_feeds, e.g. "/v1/eu-energy" or "/v1/regime".

    Returns:
        JSON sample (marked preview) with price and whether it is a stored real answer or a documented example.
    """
    p = "/" + path.strip().strip("/")
    if not p.startswith("/v1/") or any(c in p for c in "?#.."):
        return json.dumps({"error": "give a feed path like /v1/eu-energy"})
    try:
        return json.dumps(_get(p + "/preview"), ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": f"preview not available: {e}"})

def how_to_pay() -> str:
    """Explain how an agent calls and pays for a feed (no account, no API key).

    Returns:
        Step-by-step x402 instructions and discovery links.
    """
    return json.dumps({
        "steps": ["GET the feed url; unpaid requests get HTTP 402 with a base64 PAYMENT-REQUIRED header stating the price",
                  "sign the payment with any x402 client (USDC on Base, eip155:8453) and retry with a PAYMENT-SIGNATURE header",
                  "the answer arrives with a PAYMENT-RESPONSE receipt; you are only charged when data is delivered"],
        "try_free": "send header X-Trial: 1 for a few free answers per client",
        "links": {"llms_txt": BASE + "/llms.txt", "catalog": BASE + "/v1/feeds", "openapi": BASE + "/openapi.json",
                  "mcp": BASE + "/mcp", "datasets": "https://huggingface.co/datasets/agentdatadesk/x402-feed-catalog"}})

with gr.Blocks(title="Agent Data Desk feed finder") as demo:
    gr.Markdown("# Agent Data Desk feed finder\nFree MCP tools to find and preview pay-per-call data feeds for AI agents "
                "(x402, USDC on Base, no API key). Add this Space as an MCP server, or try the tools below.")
    with gr.Tab("Find feeds"):
        t = gr.Textbox(label="Topic", placeholder="electricity, funding, cve ...")
        o = gr.Code(language="json")
        gr.Button("Search").click(find_feeds, t, o)
    with gr.Tab("Preview"):
        p = gr.Textbox(label="Feed path", value="/v1/eu-energy")
        o2 = gr.Code(language="json")
        gr.Button("Preview").click(preview_feed, p, o2)
    with gr.Tab("How to pay"):
        o3 = gr.Code(language="json")
        gr.Button("Show").click(how_to_pay, None, o3)

if __name__ == "__main__":
    demo.launch(mcp_server=True)
