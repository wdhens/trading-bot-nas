// Exact figures from the Dutch income tax act (Wet inkomstenbelasting 2001), tax year 2026.
// A free sample: 40 parameters with article numbers plus the bracket tables of art. 2.10 and 2.12.
// Source: wetten.overheid.nl (law version 2026-02-21). Informational only, not tax advice.
import { readFileSync } from "node:fs";

export const SOURCE = "Source: wetten.overheid.nl";
const DATA = JSON.parse(readFileSync(new URL("./data.json", import.meta.url), "utf8"));

/** Dataset description: law, version, tax year, source and disclaimer. */
export function meta() { return { ...DATA.meta }; }

/** All sample parameters, optionally for one article. */
export function parameters(article) {
  return DATA.parameters.filter((r) => article === undefined || r.article === String(article)).map((r) => ({ ...r }));
}

/** Parameters whose description or condition contains the text (case-insensitive, Dutch). */
export function find(text) {
  const t = String(text).toLowerCase();
  return DATA.parameters.filter((r) => (r.parameter + " " + r.condition).toLowerCase().includes(t)).map((r) => ({ ...r }));
}

/** The bracket table of an article ('2.10' or '2.12') as rows of strings, as printed in the law. */
export function table(article) {
  const t = DATA.tables.find((x) => x.article === String(article));
  if (!t) throw new RangeError("no table for article " + article + " in this sample");
  return t.rows.map((r) => [...r]);
}

/**
 * Tax by the table of art. 2.10 on taxable income from work and home, in euros.
 * Only the table amount: it leaves out the national insurance premiums and every tax credit (heffingskorting),
 * so it is not what a person pays. Up to 38.883: 8,10%; to 78.426: 3.149 + 37,56% of the part above 38.883;
 * above: 18.001 + 49,50% of the part above 78.426.
 */
export function box1Tax(income) {
  if (!(income >= 0)) throw new RangeError("income must not be negative");
  const r = (x) => Math.round(x * 100) / 100;
  if (income <= 38883) return r(income * 0.081);
  if (income <= 78426) return r(3149 + (income - 38883) * 0.3756);
  return r(18001 + (income - 78426) * 0.495);
}
