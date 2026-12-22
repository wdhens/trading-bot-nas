import sys
F=sys.argv[1]; s=open(F).read()
def r(a,b,n=1):
    global s
    assert s.count(a)==n,(s.count(a),a[:90]); s=s.replace(a,b)
r('''    for i, p in enumerate(usable[:2]):           # a refused purchase is tried in the second pool before it counts
        if p["quote"] == "usdc" and not usdc_in:
''','''    # a refused purchase is tried in the second pool, and then 20 times smaller: some tokens cap a purchase or a wallet
    for i, p in enumerate(usable[:2] + usable[:1]):
        if i == len(usable[:2]):
            s.size, usdc_in = s.size // 20, usdc_in // 20
        if p["quote"] == "usdc" and not usdc_in:
''')
r('''        if _sim_ok(buy) and amount:
            break
    out.update({"tested": True, "venue": p["venue"]''','''        if _sim_ok(buy) and amount:
            if i == len(usable[:2]):
                out["purchase_refused_above"] = "{:g} {}".format(s.size / 1e18, s.native)
                out["size"] = out["purchase_refused_above"]
            break
    out.update({"tested": True, "venue": p["venue"]''')
r('''    if worst >= SIM_TAX_CRITICAL:
        return _dim("critical", "simulated trade''','''    if sim.get("purchase_refused_above") and worst < SIM_TAX_CRITICAL:
        return _dim("elevated", "the token caps purchases {}: a 20 times larger purchase was refused, this one went through and could be sold; {}".format(where, cost))
    if worst >= SIM_TAX_CRITICAL:
        return _dim("critical", "simulated trade''')
r('''    out["largest_sale_that_worked_pct"] = sim.get("largest_sale_that_worked_pct")
    fam =''','''    out["largest_sale_that_worked_pct"] = sim.get("largest_sale_that_worked_pct")
    if sim.get("purchase_refused_above"):
        out["purchase_refused_above"] = sim["purchase_refused_above"]
    fam =''')
open(F,"w").write(s)
