import test from "node:test";
import assert from "node:assert/strict";
import * as t from "../index.js";

test("meta and counts", () => {
  assert.equal(t.meta().tax_year, 2026);
  assert.equal(t.parameters().length, 40);
  assert.ok(t.parameters("2.10").every((r) => r.article === "2.10"));
});
test("find", () => { assert.ok(t.find("zelfstandigenaftrek").some((r) => r.value === "€ 1.200")); });
test("table matches formula", () => {
  const rows = t.table("2.10");
  assert.equal(rows.at(-3)[3], "8,10%"); assert.equal(rows.at(-2)[3], "37,56%"); assert.equal(rows.at(-1)[3], "49,50%");
  assert.equal(rows.at(-2)[2], "€ 3.149"); assert.equal(rows.at(-1)[2], "€ 18.001");
});
test("box1Tax continuous", () => {
  assert.ok(Math.abs(t.box1Tax(38883) - t.box1Tax(38883.01)) < 1);
  assert.ok(Math.abs(t.box1Tax(78426) - t.box1Tax(78426.01)) < 1);
  assert.equal(t.box1Tax(0), 0);
  assert.equal(t.box1Tax(50000), 7324.55);
  assert.throws(() => t.box1Tax(-1));
});
