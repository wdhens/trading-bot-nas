import { z } from "zod";
import { type DataDeskClient, DataDeskError, NotSoldError } from "./client.js";

/** One tool, independent of any agent framework. */
export interface ToolDefinition {
  name: string;
  description: string;
  inputSchema: z.ZodObject;
  /** Runs the tool. A failed call returns `{ error }`, so the model can read what went wrong. */
  run(client: DataDeskClient, input: unknown): Promise<unknown>;
}

function define<Shape extends z.ZodRawShape>(
  name: string,
  description: string,
  shape: Shape,
  run: (client: DataDeskClient, input: z.infer<z.ZodObject<Shape>>) => Promise<unknown>,
): ToolDefinition {
  const inputSchema = z.object(shape);
  return {
    name,
    description,
    inputSchema,
    async run(client, input) {
      const parsed = inputSchema.safeParse(input ?? {});
      if (!parsed.success) return { error: `Invalid input: ${z.prettifyError(parsed.error)}` };
      try {
        return await run(client, parsed.data);
      } catch (error) {
        if (error instanceof DataDeskError) return { error: error.message };
        throw error;
      }
    },
  };
}

async function answer(client: DataDeskClient, path: string, params: Record<string, unknown> = {}) {
  const body = await client.get(path, params);
  return { data: body.data, answered_at: body.timestamp, cache_age_sec: body.cache?.age_sec };
}

export const toolDefinitions: ToolDefinition[] = [
  define(
    "crypto_market_regime",
    "Check whether crypto market conditions favour taking risk before opening or resizing a position. Returns a " +
      "label (risk_on, risk_off, neutral or liquidity_stress) with a confidence, the " +
      "reason and the evidence. Rule-based, not investment advice. Costs about $0.02. In a running agent, call the free " +
      "market_signal_changed first and pay again only when it says true.",
    { coin: z.string().optional().describe("Ticker for one coin, such as ETH. Leave out for the whole market.") },
    (client, { coin }) => answer(client, "/v1/regime", { coin }),
  ),
  define(
    "market_signal_changed",
    "Check for free whether a market signal changed since your last paid answer, before paying for it again. Returns " +
      "changed: true, false, or null when unknown. Null does not mean unchanged. It does not return the new state. It " +
      "covers the regime of the whole market and the breadth of 12 large coins (signal), so it says nothing about an " +
      "answer for one coin.",
    {
      signal: z
        .enum(["regime", "signal"])
        .describe("The signal to check. Each one is the feed /v1/<signal>."),
      since: z.number().int().describe("The answered_at value of your last paid answer, in unix seconds."),
    },
    (client, { signal, since }) => client.changed(`/v1/${signal}`, since),
  ),
  define(
    "crypto_event_risk",
    "Get upcoming events that can move crypto: Fed decisions, option expiries and recent DeFi exploits. Returns a " +
      "normal, elevated or high risk level with the reasons. Costs about $0.005.",
    {},
    (client) => answer(client, "/v1/event-risk"),
  ),
  define(
    "token_check",
    "Check an EVM token for red flags right before buying, swapping or accepting it. Returns a decision (AVOID, " +
      "CAUTION, INSUFFICIENT_DATA or NO_MATERIAL_RED_FLAGS_DETECTED) with the reason, and what was not checked. A " +
      "result without red flags does not mean the token is safe, and on a new token it can change within minutes. " +
      "Not investment advice. Free on Base, Ethereum and most other chains, with a limit on new checks per hour. The " +
      "more detailed answer on BNB Chain costs about $0.005.",
    {
      token: z.string().describe("Contract address: 0x and 40 hex characters."),
      chain: z.string().default("base").describe("Chain name, such as base, ethereum, arbitrum, polygon or bnb."),
    },
    async (client, { token, chain }) => {
      try {
        return await answer(client, "/v1/token-check", { token, chain });
      } catch (error) {
        if (error instanceof NotSoldError) return { data: await client.freeCheck(token, chain) };
        throw error;
      }
    },
  ),
  define(
    "token_risk",
    "List the powers an EVM token contract gives its owner, in more detail than token_check. Shows whether it " +
      "is upgradeable, who owns it, and whether it can mint, pause, blacklist or change fees. Also lists what was " +
      "not checked. Costs about $0.01.",
    {
      token: z.string().describe("Contract address: 0x and 40 hex characters."),
      chain: z.string().default("base").describe("Chain name, such as base, ethereum, arbitrum, polygon or bnb."),
    },
    (client, { token, chain }) => answer(client, "/v1/token-risk", { token, chain }),
  ),
  define(
    "liquidity_pool_check",
    "Check whether a Uniswap v3 pool's trading fees cover the expected impermanent loss. Use before providing " +
      "liquidity. Returns fee APR, expected 7-day loss, net result and a verdict. Costs about $0.02.",
    {
      pool: z.string().describe("Token pair, such as ETH-USDC."),
      chain: z.enum(["base", "arbitrum"]).optional().describe("Chain of the pool. Leave out to let the server choose."),
      range_pct: z.number().optional().describe("Width of the price range in percent, such as 10 for plus or minus 10%."),
    },
    (client, { pool, chain, range_pct }) => answer(client, "/v1/pool-check", { pool, chain, range: range_pct }),
  ),
  define(
    "electricity_prices_europe",
    "Get European day-ahead wholesale electricity prices, to plan charging, heating or compute. Returns the price " +
      "now, today's average, lowest and highest, and the cheapest 3-hour block ahead. Prices exclude taxes. Costs " +
      "about $0.005.",
    {
      zone: z
        .string()
        .optional()
        .describe("Bidding zone, such as NL, DE-LU, FR or NO2, to include every price slot ahead. Leave out for all zones."),
    },
    (client, { zone }) => answer(client, "/v1/eu-energy", { zone }),
  ),
  define(
    "package_vulnerability_check",
    "Check one exact package version for known vulnerabilities before installing or upgrading it. Returns patch_now, " +
      "patch_soon, monitor or clean, with the advisories and fixed versions. Costs about $0.01.",
    {
      ecosystem: z
        .enum(["npm", "pypi", "go", "maven", "nuget", "rubygems", "crates.io", "packagist"])
        .describe("Package registry."),
      name: z.string().describe("Package name, such as lodash."),
      version: z.string().describe("Exact version, such as 4.17.20."),
    },
    (client, input) => answer(client, "/v1/package-risk", input),
  ),
  define(
    "ask_data_question",
    'Get one fact in a fixed question format: "fx USD JPY 100", "tvl aave", "chain Base", "cve CVE-2021-44228", ' +
      '"price ETH", "energy DE-LU", "weather NL" or "fear-greed". Free text outside these formats is ' +
      "refused, at no cost. Costs about $0.01.",
    { question: z.string().describe("The question, in one of the listed formats.") },
    (client, { question }) => answer(client, "/v1/ask", { q: question }),
  ),
  define(
    "list_data_feeds",
    "List the available data feeds with their price and parameters. Free. Use before call_data_feed.",
    {
      search: z
        .string()
        .optional()
        .describe('Words to look for, such as "stablecoin" or "lending rates". Leave out for every feed.'),
    },
    async (client, { search }) => {
      const words = (search ?? "").toLowerCase().split(/\s+/).filter(Boolean);
      const feeds = (await client.catalogue()).filter((feed) => {
        const text = `${feed.path} ${feed.title} ${feed.description}`.toLowerCase();
        return feed.price_usd <= client.maxPriceUsd && words.every((word) => text.includes(word));
      });
      return {
        feeds: feeds.map((feed) => ({
          path: feed.path,
          title: feed.title,
          price_usd: feed.price_usd,
          ...(words.length > 0 && {
            description: feed.description,
            required_params: feed.query_parameters ?? {},
            optional_params: feed.optional_query_parameters ?? {},
          }),
        })),
      };
    },
  ),
  define(
    "call_data_feed",
    "Call any feed found with list_data_feeds. Costs the price shown there.",
    {
      path: z.string().describe("Feed path, such as /v1/lending-rates."),
      params_json: z
        .string()
        .default("{}")
        .describe('Query parameters as a JSON object, such as {"asset": "USDC"}.'),
    },
    async (client, { path, params_json }) => {
      let params: unknown;
      try {
        params = JSON.parse(params_json || "{}");
      } catch {
        params = undefined;
      }
      if (typeof params !== "object" || params === null || Array.isArray(params)) {
        throw new DataDeskError('params_json must be a JSON object, such as {"asset": "USDC"}.');
      }
      return answer(client, path, params as Record<string, unknown>);
    },
  ),
];
