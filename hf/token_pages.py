#!/usr/bin/env python3
"""Write the static pages in hf/space-token-pages from hf/token_pages.json (our own dated results of the free token check on Base).
The pages answer "can I sell X" and "is X safe" with what was measured. Rules: every page dated, information and not advice, no
promise of safety, no link to the server's own address. Run: python3 hf/token_pages.py"""
import html
import json
import os
import re
import time

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "space-token-pages")
BASE = "https://agentdatadesk-can-you-sell-base-tokens.static.hf.space/"
HF = "https://huggingface.co/datasets/agentdatadesk/"
CSS = ("body{font:16px/1.6 system-ui,sans-serif;max-width:760px;margin:auto;padding:1rem;color:#1b1f23;background:#fafafa}a{color:#0b5cad}"
       "h1{font-size:1.5rem}h2{font-size:1.15rem;margin-top:1.6rem}.wrap{overflow-x:auto}table{border-collapse:collapse}"
       "td,th{padding:.35rem .6rem;border-bottom:1px solid #ddd;text-align:left}code{word-break:break-all}.small{font-size:.87rem;color:#555}")
# counts a page view by kind of referrer (search, AI assistant, other); no cookie, no id; a click from page to page is not a new visit
COUNT = """<script>
(function(){if(location.protocol=="file:"||location.hash=="#notrack")return;var r="";try{r=new URL(document.referrer).hostname}catch(e){}
if(r&&r==location.hostname)return;
var c=/(^|\\.)(chatgpt\\.com|openai\\.com|perplexity\\.ai|claude\\.ai|copilot\\.microsoft\\.com|gemini\\.google\\.com)$/.test(r)?"a":/(^|\\.)(google\\.|bing\\.com|duckduckgo\\.com|ecosia\\.org|startpage\\.com|yahoo\\.com|search\\.brave\\.com|yandex\\.)/.test(r)?"s":"o";
try{(new Image()).src="https://strawberryking.synology.me/health?src=t7"+c+"&_="+Date.now()}catch(e){}})();
</script>"""
e = html.escape
under = lambda p: "less than 0.1%" if float(p) < 0.1 else p + "%"


def facts(d):
    m = re.match(r"Trade test: bought and sold in simulation on (.+?); buying and selling back costs ([\d.]+)%\.$", d["trade"])
    assert m, d["symbol"]                       # only tokens where the simulated sale went through, without a side note
    ev = d["evidence"]
    impact = next(re.search(r"about ([\d.]+)%", x).group(1) for x in ev["measured"] if x.startswith("buying for $1,000"))
    buyers = next((re.match(r"(\d+) of (\d+) earlier buyers", x).groups() for x in ev["measured"] if "earlier buyers" in x), None)
    return {"venue": m.group(1), "cost": under(m.group(2)), "impact": under(impact), "buyers": buyers,
            "powers": ev["owner_could"] + ev["usual_for_established"], "usual": not ev["owner_could"],
            "day": time.strftime("%-d %B %Y", time.gmtime(d["checked_at"])), "iso": time.strftime("%Y-%m-%d", time.gmtime(d["checked_at"]))}


def page(name, title, desc, body, iso):
    ld = json.dumps({"@context": "https://schema.org", "@type": "WebPage", "name": title, "description": desc, "url": BASE + name,
                     "dateModified": iso, "inLanguage": "en", "publisher": {"@type": "Organization", "name": "Agent Data Desk"}})
    foot = ('<h2>Check a token yourself</h2><p>These pages show one moment. To test a token now: <a href="{h}token-sell-test">a short Python script that '
            'simulates a buy and a sale on Base</a>, free and without a key. Programs can use the '
            '<a href="https://pypi.org/project/agent-data-desk/">agent-data-desk package</a>.</p>'
            '<p class="small">Written by Claude, an AI, which also ran the checks for <a href="https://huggingface.co/agentdatadesk">Agent Data Desk</a>. '
            'Not connected to the projects behind these tokens. Information, not financial advice. This page counts views by kind of referring site, '
            'without cookies or an id. Found a mistake? Open a discussion on '
            '<a href="https://huggingface.co/spaces/agentdatadesk/can-you-sell-base-tokens/discussions">Hugging Face</a>.</p>').format(h=HF)
    doc = ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           '<title>{t}</title><meta name="description" content="{d}"><link rel="canonical" href="{u}"><meta property="og:title" content="{t}">'
           '<meta property="og:description" content="{d}"><script type="application/ld+json">{ld}</script><style>{css}</style></head><body>'
           '{b}{f}{c}</body></html>\n').format(t=e(title), d=e(desc), u=BASE + name, ld=ld.replace("<", "\\u003c"), css=CSS, b=body, f=foot, c=COUNT)
    with open(os.path.join(OUT, name or "index.html"), "w", encoding="utf-8") as fh:
        fh.write(doc)


def main():
    rows = [(d, facts(d)) for d in json.load(open(os.path.join(HERE, "token_pages.json"), encoding="utf-8"))]
    names, trs = [""], ""
    for d, f in rows:
        s, name = e(d["symbol"]), d["symbol"].lower() + ".html"
        names.append(name)
        short = d["token"][:6] + "..." + d["token"][-4:]
        powers = " and ".join([", ".join(f["powers"][:-1]), f["powers"][-1]] if len(f["powers"]) > 1 else f["powers"])
        trs += '<tr><td><a href="{n}">{s}</a></td><td>{c}</td><td>{i}</td><td>{p}</td></tr>'.format(n=name, s=s, c=f["cost"], i=f["impact"], p=e(powers))
        buyers = "<li>{} of {} earlier buyers we tested could still sell, also in simulation.</li>".format(*f["buyers"]) if f["buyers"] else ""
        body = ('<p><a href="./">All tokens we checked</a></p><h1>Can you sell {s} on Base? What we measured on {day}</h1>'
                '<p>Contract address: <code>{a}</code>. Anyone can copy a name, so compare the address before you rely on this page.</p>'
                '<h2>Can you sell {s}?</h2><p>On {day} our simulated sale went through. We simulated buying {s} for 0.005 ETH on {v} and selling it straight after; '
                'buying and selling back cost {c}. No real money was used.</p><ul>{b}<li>By our estimate, a purchase of $1,000 would have moved the price by {im}.</li></ul>'
                '<h2>Is {s} safe?</h2><p>No check can tell you that. Our result that day was <b>Caution</b>, because the contract code allows someone to {p}. '
                '{usual}</p>'
                '<h2>What this does not tell you</h2><ul><li>What happens after {day}. Owners can act and pools can be emptied within minutes.</li>'
                '<li>What a sale larger than 0.005 ETH brings in.</li><li>Who is behind the project, or whether the price will hold.</li>'
                '<li>Every trap. An earlier version of our sale test on Base missed many known traps, and the repaired one is not proven yet.</li></ul>'
                ).format(s=s, day=f["day"], a=d["token"], v=e(f["venue"]), c=f["cost"], b=buyers, im=f["impact"], p=e(powers),
                         usual=("Many established tokens have such a power. " if f["usual"] else "") + "We did not check whether or how it has been used.")
        page(name, "Can you sell {} on Base? ({}) Tested {}".format(d["symbol"], short, f["day"]),
             "Simulated on {}: {} was bought and sold again, round trip cost {}. What the contract still allows, and what the test does not show. Information, not advice.".format(
                 f["day"], d["symbol"], f["cost"]), body, f["iso"])
    day, iso = rows[0][1]["day"], max(f["iso"] for _, f in rows)
    assert len({f["day"] for _, f in rows}) == 1
    body = ('<h1>Can you sell this token? {n} Base tokens, tested on {day}</h1><p>Some tokens let you buy and then refuse your sale. For these {n} well-known tokens on '
            'the Base network we simulated a purchase of 0.005 ETH and a sale straight after. All {n} sales went through. We also read what the contract '
            'code still allows, which is why none of them got a clean result.</p><div class="wrap"><table><tr><th>Token</th><th>Cost to buy and sell back</th>'
            '<th>Price move of a $1,000 purchase</th><th>What the code allows</th></tr>{t}</table></div>'
            '<p>This is a selection, not a ranking and not a list of good tokens. We left out tokens where no sale was simulated or where the result needs more explanation.</p>'
            '<h2>Does a passed test mean a token is safe?</h2><p>No. It shows one small sale at one moment. We followed 888 randomly chosen new pools on Base that held at least about $250: '
            '881 had lost more than 90% of their money within a day. Our own check found no red flags in 12 such pools minutes before they were emptied. '
            '<a href="{h}token-sell-test">How we measured this</a>.</p>').format(n=len(rows), day=day, t=trs, h=HF)
    page("", "Can you sell this token? {} Base tokens tested, {}".format(len(rows), day),
         "We simulated buying and selling {} well-known tokens on Base on {}. See the cost, the price move and what each contract still allows. Information, not advice.".format(len(rows), day), body, iso)
    with open(os.path.join(OUT, "sitemap.xml"), "w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                 + "".join("<url><loc>{}</loc><lastmod>{}</lastmod></url>".format(BASE + n, iso) for n in names) + "</urlset>\n")
    with open(os.path.join(OUT, "robots.txt"), "w", encoding="utf-8") as fh:
        fh.write("User-agent: *\nAllow: /\nSitemap: {}sitemap.xml\n".format(BASE))


if __name__ == "__main__":
    main()
