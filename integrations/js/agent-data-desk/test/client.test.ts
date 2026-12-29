import assert from "node:assert/strict";
import { test } from "node:test";
import { generateText, isStepCount } from "ai";
import { MockLanguageModelV4 } from "ai/test";
import { DataDeskClient, type DataDeskOptions, dataDeskTools, toolDefinitions } from "../src/index.js";

delete process.env.X402_PRIVATE_KEY;
delete process.env.AGENT_DATA_DESK_TOKEN;

const KEY = `0x${"11".repeat(32)}`; // throwaway test key, never funded
const OK = { data: { label: "neutral" }, cache: { age_sec: 5 } };
const CATALOGUE = {
  endpoints: [
    { path: "/v1/regime", title: "Regime", price_usd: 0.02, description: "Crypto regime" },
    { path: "/v1/pass", title: "Pass", price_usd: 5, description: "30-day pass" },
  ],
};

function quote(change: object = {}, error = "PAYMENT-SIGNATURE header is required"): Response {
  const body = {
    x402Version: 2,
    error,
    resource: { url: "https://example.test/v1/regime", description: "", mimeType: "application/json" },
    accepts: [
      {
        scheme: "exact",
        network: "eip155:8453",
        amount: "20000",
        asset: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
        payTo: "0xC9eebecb1d0AfF4fb2B9978516E075A33639892C",
        maxTimeoutSeconds: 60,
        extra: { name: "USD Coin", version: "2" },
        ...change,
      },
    ],
  };
  const header = Buffer.from(JSON.stringify(body)).toString("base64");
  return Response.json(body, { status: 402, headers: { "PAYMENT-REQUIRED": header } });
}

function setup(options: DataDeskOptions, ...replies: Response[]) {
  const calls: { url: URL; headers: Headers; redirect?: string }[] = [];
  const fake = async (input: unknown, init?: RequestInit) => {
    const url = new URL(String(input));
    calls.push({ url, headers: new Headers(init?.headers), redirect: init?.redirect });
    if (url.pathname === "/v1/feeds") return Response.json(CATALOGUE);
    const reply = replies.shift();
    assert.ok(reply, "unexpected request");
    return reply;
  };
  return { calls, client: new DataDeskClient({ ...options, fetch: fake as typeof fetch }) };
}

const signed = (call: { headers: Headers }) => call.headers.has("PAYMENT-SIGNATURE");

test("uses the free trial without a wallet", async () => {
  const { client, calls } = setup({}, Response.json(OK), quote({}, "Free trial used up"));
  assert.deepEqual((await client.get("/v1/regime", { coin: "ETH", x: undefined })).data, { label: "neutral" });
  assert.equal(calls[0]?.headers.get("X-Trial"), "1");
  assert.equal(calls[0]?.url.search, "?coin=ETH");
  assert.equal(calls[0]?.redirect, "manual");
  await assert.rejects(client.get("/v1/regime"), /X402_PRIVATE_KEY/);
});

test("pays from the wallet and stays inside the budget", async () => {
  const { client, calls } = setup({ privateKey: KEY, budgetUsd: 0.03 }, quote(), Response.json(OK), quote());
  await client.get("/v1/regime");
  await assert.rejects(client.get("/v1/regime"), /budget/);
  assert.deepEqual(calls.map(signed), [false, true, false]);
  assert.equal(client.signedUsd, 0.02);
});

test("parallel calls cannot pass the budget together", async () => {
  const { client, calls } = setup({ privateKey: KEY, budgetUsd: 0.03 }, quote(), quote(), Response.json(OK));
  const results = await Promise.allSettled([client.get("/v1/regime"), client.get("/v1/regime")]);
  assert.deepEqual(results.map((r) => r.status).sort(), ["fulfilled", "rejected"]);
  assert.equal(calls.filter(signed).length, 1);
});

for (const change of [
  { payTo: `0x${"22".repeat(20)}` },
  { asset: `0x${"33".repeat(20)}` },
  { network: "eip155:1" },
  { scheme: "upto" },
  { amount: "60000" },
]) {
  test(`does not sign a payment with ${JSON.stringify(change)}`, async () => {
    const { client, calls } = setup({ privateKey: KEY }, quote(change));
    await assert.rejects(client.get("/v1/regime"));
    assert.equal(calls.length, 1);
    assert.equal(client.signedUsd, 0);
  });
}

test("does not pay for a wrong query, and never shows the key", async () => {
  const { client, calls } = setup({ privateKey: KEY }, quote({}, "Invalid query: Missing parameter 'pool'"));
  await assert.rejects(client.get("/v1/pool-check"), /Missing parameter/);
  assert.equal(calls.length, 1);
  const bad = setup({ privateKey: "0xsecret" }, quote());
  await assert.rejects(bad.client.get("/v1/regime"), (error: Error) => !error.message.includes("secret") && !error.cause);
});

test("sends a prepaid token and refuses expensive feeds", async () => {
  const { client, calls } = setup({ token: "adt_test" }, Response.json(OK));
  await client.get("/v1/regime");
  assert.equal(calls.at(-1)?.headers.get("Authorization"), "Bearer adt_test");
  await assert.rejects(client.get("/v1/pass"), /limit per call/);
});

test("calls feed paths only", async () => {
  const { client, calls } = setup({});
  for (const path of ["https://evil.test/v1/x", "/v1/../admin", "/v1/x?y=1", "/requests"]) {
    await assert.rejects(client.get(path), /Not a feed path/);
  }
  assert.equal(calls.length, 0);
});

test("tools return errors as data", async () => {
  const { client } = setup({}, Response.json({ error: "Upstream feed error" }, { status: 502 }));
  const run = (name: string, input: unknown) => toolDefinitions.find((d) => d.name === name)?.run(client, input);
  assert.match(JSON.stringify(await run("crypto_event_risk", {})), /Upstream/);
  assert.match(JSON.stringify(await run("call_data_feed", { path: "/v1/regime", params_json: "[1]" })), /JSON object/);
  assert.match(JSON.stringify(await run("token_risk", {})), /Invalid input/);
  assert.equal(JSON.stringify(await run("list_data_feeds", {})).includes("/v1/pass"), false);
});

const mcp = (answer: unknown, change: object = {}) =>
  Response.json({ jsonrpc: "2.0", id: 1, result: { content: [{ type: "text", text: JSON.stringify(answer) }], ...change } });

test("token_check uses the free checker where nothing is sold", async () => {
  const notSold = Response.json({ error: "Not for sale on base", free_check: "https://example.test/check" }, { status: 422 });
  const { client, calls } = setup({ privateKey: KEY }, notSold, mcp({ decision: "CAUTION" }));
  const tool = toolDefinitions.find((d) => d.name === "token_check");
  assert.deepEqual(await tool?.run(client, { token: "0xabc" }), { data: { decision: "CAUTION" } });
  assert.equal(calls[1]?.url.pathname, "/mcp");
  assert.equal(calls.some(signed), false);
  assert.equal(client.signedUsd, 0);
});

test("a free check sends no prepaid token, and a failed one throws", async () => {
  const { client, calls } = setup(
    { token: "adt_test" },
    mcp({ decision: "CAUTION" }),
    Response.json({ error: { message: "bad token" } }),
    mcp({}, { isError: true }),
    mcp("text"),
    Response.json({ error: "Too many checks" }, { status: 429 }),
  );
  await client.freeCheck("0xabc");
  assert.equal(calls[0]?.headers.has("Authorization"), false);
  for (let i = 0; i < 4; i++) await assert.rejects(client.freeCheck("0xabc"), { name: "DataDeskError" });
});

test("the change check is always free", async () => {
  for (const options of [{}, { privateKey: KEY }, { token: "adt_test" }]) {
    const { client, calls } = setup(
      options,
      Response.json({ changed: null }),
      Response.json({ error: "Not found" }, { status: 404 }),
      quote(),
    );
    const check = toolDefinitions.find((d) => d.name === "market_signal_changed");
    const run = () => check?.run(client, { signal: "regime", since: 1797900000 });
    assert.deepEqual(await run(), { changed: null });
    assert.match(JSON.stringify(await run()), /unknown/);
    assert.match(JSON.stringify(await run()), /error/);
    assert.equal(calls[0]?.url.searchParams.get("feed"), "/v1/regime");
    for (const call of calls) {
      assert.ok(!signed(call) && !call.headers.has("X-Trial") && !call.headers.has("Authorization"));
    }
  }
});

test("runs inside the AI SDK", async () => {
  const { client, calls } = setup({}, Response.json(OK));
  const usage = { inputTokens: { total: 1 }, outputTokens: { total: 1 } };
  let step = 0;
  const model = new MockLanguageModelV4({
    doGenerate: async () =>
      (step++ === 0
        ? {
            content: [{ type: "tool-call", toolCallId: "1", toolName: "crypto_market_regime", input: '{"coin":"ETH"}' }],
            finishReason: { unified: "tool-calls" },
            usage,
            warnings: [],
          }
        : { content: [{ type: "text", text: "done" }], finishReason: { unified: "stop" }, usage, warnings: [] }) as never,
  });
  const result = await generateText({ model, prompt: "x", tools: dataDeskTools(client), stopWhen: isStepCount(2) });
  assert.equal(result.text, "done");
  assert.equal(calls[0]?.url.search, "?coin=ETH");
});
