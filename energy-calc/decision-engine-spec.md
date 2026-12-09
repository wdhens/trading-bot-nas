# Household energy + mobility decision engine (concept)

Draft by local Qwen 4, edited by Claude. Not built beyond the calculators in this folder.

## Core
- One endpoint: POST /decide {decision_type, inputs, constraints}. Typed JSON in and out. Deterministic, rule-based.
- Every answer returns: recommendation, low/base/high yearly EUR, confidence, assumptions used, data sources with dates, and "what would change this answer".
- Decision types: contract_fixed_vs_dynamic (p1_vs_dynamic.py, calc.py), ev_vs_diesel (car_tco.py), ev_charging (ev_scenario.py), battery, boiler, heat_pump, solar.
- Cross-decision coupling inside the engine: an EV adds kWh and a night-charging profile that changes the contract answer; a battery changes the export value; export fee and feed-in rate drive both.

## Surfaces
- People: a short wizard (annual km, kWh bought/exported, current tariffs, car data) with a what-if slider.
- Agents: OpenAPI spec, an MCP tool, llms.txt, priced per call. Same engine.

## Privacy
Raw smart-meter data stays local: an open-source CLI computes locally, or the user pastes yearly aggregates. No profile stored server-side.

## Claude corrections to Qwen's plan
- Do not lead with EV-vs-diesel: many free calculators exist (consumer organisations, car clubs). Our edge is the coupling with real household energy data and the Dutch post-saldering rules, so the MVP is the contract decision plus EV charging, with EV-vs-diesel as an add-on.
- Placeholders (taxes, subsidies, prices) must be dated and sourced; stale rules are the main risk.
- Output must say "estimate, not financial advice" and avoid recommending specific suppliers if affiliate-linked.

## First car result (placeholder inputs, NOT the owner's car)
Keeping a 8,000 EUR diesel (5.5 l/100 km, 12,000 km/yr) vs buying a 35,000 EUR EV: EV costs about 1,060 EUR/yr more; break-even about 36,000 km/yr. An early EV replacement rarely pays unless the diesel is due for expensive replacement or the EV is cheaper/used. Needs the owner's real car data.
