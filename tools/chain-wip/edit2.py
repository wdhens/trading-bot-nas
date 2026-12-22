import sys
p=sys.argv[1];s=open(p).read()
def r(a,b,n=1):
    global s
    assert s.count(a)==n,(s.count(a),a[:80]); s=s.replace(a,b)
r('''    r = s.round_trip(p, amount, usdc_in)
    if not r["ok"]:
        r = s.round_trip(p, amount, usdc_in, delayed=True)
        out["cooldown_after_buy"] = r["ok"]
    out["sell_ok"] = r["ok"]
''','''    r = s.round_trip(p, amount, usdc_in)
    if not r["ok"]:
        # 3.115.4: some tokens refuse the sale of a whole balance or of more than a set amount. That is not "cannot be sold".
        for share in SIM_SMALLER_SALES:
            part = s.round_trip(p, int(amount * share), usdc_in)
            if part["ok"]:
                amount, r = int(amount * share), dict(part, got=int(part["got"] / share))
                if share < 0.99:
                    out["largest_sale_that_worked_pct"] = round(100 * share)
                break
    if not r["ok"]:
        r = s.round_trip(p, amount, usdc_in, delayed=True)
        out["cooldown_after_buy"] = r["ok"]
    out["sell_ok"] = r["ok"]
''')
r('SIM_DEADLINE_SEC = 25\n','SIM_SMALLER_SALES = (0.99, 0.5, 0.1, 0.01)      # tried in this order when selling the whole purchase is refused\nSIM_DEADLINE_SEC = 25\n')
r('''    worst = max(bt or 0.0, st or 0.0, loss)
''','''    worst = max(bt or 0.0, st or 0.0, loss)
    if sim.get("largest_sale_that_worked_pct"):
        return _dim("critical" if worst >= SIM_TAX_CRITICAL else "elevated", "the whole purchase cannot be sold at once {}: a sale of {}% of it went through; {}".format(
            where, sim["largest_sale_that_worked_pct"], cost))
''')
r('''    out["sale_left_after_owner_exit_pct"] = sim_worst_exit(sim)[0]
''','''    out["sale_left_after_owner_exit_pct"] = sim_worst_exit(sim)[0]
    out["largest_sale_that_worked_pct"] = sim.get("largest_sale_that_worked_pct")
''')
r('''    trap = {True: " The owner can stop''','''    if tt.get("largest_sale_that_worked_pct"):
        return "Trade test: in our simulation the whole purchase could not be sold at once; a sale of {}% of it went through.".format(tt["largest_sale_that_worked_pct"])
    trap = {True: " The owner can stop''')
open(p,'w').write(s)
