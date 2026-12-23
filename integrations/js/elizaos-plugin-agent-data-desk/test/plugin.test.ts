import assert from "node:assert/strict";
import { test } from "node:test";
import { AgentRuntime, type IAgentRuntime } from "@elizaos/core";
import plugin from "../src/index.js";

const action = (name: string) => {
  const found = plugin.actions?.find((entry) => entry.name === name);
  assert.ok(found, name);
  return found;
};

test("actions describe their parameters", () => {
  assert.equal(plugin.actions?.length, 11);
  const [pool, chain, range] = action("LIQUIDITY_POOL_CHECK").parameters ?? [];
  assert.deepEqual([pool?.name, pool?.required, pool?.schema.type], ["pool", true, "string"]);
  assert.deepEqual([chain?.required, chain?.schema.enum], [false, ["base", "arbitrum"]]);
  assert.equal(range?.schema.type, "number");
  assert.equal(action("TOKEN_RISK").parameters?.[1]?.required, false);
});

test("the elizaOS runtime accepts the plugin", async () => {
  const runtime = new AgentRuntime({ character: { name: "Test", bio: ["test"] } as never });
  await runtime.registerPlugin(plugin);
  assert.ok(runtime.actions.some((entry) => entry.name === "CRYPTO_MARKET_REGIME"));
});

test("the handler uses the agent's settings and returns the answer", async (t) => {
  const seen: Headers[] = [];
  t.mock.method(globalThis, "fetch", async (_url: URL, init: RequestInit) => {
    seen.push(new Headers(init.headers));
    return Response.json({ data: { level: "normal" }, endpoints: [] });
  });
  const runtime = {
    getSetting: (key: string) => (key === "AGENT_DATA_DESK_TOKEN" ? "adt_test" : null),
  } as unknown as IAgentRuntime;
  const result = await action("CRYPTO_EVENT_RISK").handler(runtime, {} as never, undefined, { parameters: {} });
  assert.equal(result.success, true);
  assert.match(result.text ?? "", /normal/);
  assert.equal(seen.at(-1)?.get("Authorization"), "Bearer adt_test");
  assert.match(seen.at(-1)?.get("User-Agent") ?? "", /^add-elizaos\//);

  const failed = await action("TOKEN_RISK").handler(runtime, {} as never, undefined, { parameters: {} });
  assert.equal(failed.success, false);
});
