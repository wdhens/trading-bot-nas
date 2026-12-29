import { x402Client, x402HTTPClient } from "@x402/core/client";
import { ExactEvmScheme } from "@x402/evm/exact/client";
import { privateKeyToAccount } from "viem/accounts";

export const VERSION = "0.1.14";
const BASE_URL = "https://strawberryking.synology.me";
const NETWORK = "eip155:8453";
const USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
const PAY_TO = "0xc9eebecb1d0aff4fb2b9978516e075a33639892c";
const FEED_PATH = /^\/v1\/[a-z0-9-]+(\/[a-z0-9-]+)*$/;
const CATALOGUE_TTL_MS = 3_600_000;

export interface DataDeskOptions {
  /** Key of a small hot wallet with USDC on Base. Default: X402_PRIVATE_KEY. */
  privateKey?: string;
  /** Prepaid credit or pass token, used instead of a wallet. Default: AGENT_DATA_DESK_TOKEN. */
  token?: string;
  /** Highest price of one call. Default: 0.05. */
  maxPriceUsd?: number;
  /** Highest total of the wallet payments this client signs. Default: 1. */
  budgetUsd?: number;
  baseUrl?: string;
  timeoutMs?: number;
  /** Name of the framework, sent in the User-Agent header. */
  source?: string;
  fetch?: typeof globalThis.fetch;
}

export interface Feed {
  path: string;
  title: string;
  description: string;
  price_usd: number;
  query_parameters?: Record<string, string>;
  optional_query_parameters?: Record<string, string>;
}

export interface FeedAnswer {
  data: unknown;
  /** When the server answered, in unix seconds. */
  timestamp?: number;
  cache?: { age_sec?: number; stale?: boolean };
  [key: string]: unknown;
}

/** The call failed. The message is safe to show to a model. */
export class DataDeskError extends Error {
  override name = "DataDeskError";
}

/** The full answer is not sold for this token's chain. Nothing was charged. Use `freeCheck` instead. */
export class NotSoldError extends DataDeskError {
  override name = "NotSoldError";
}

/**
 * Calls the feeds. A call is paid with the prepaid token if there is one, else from the wallet over x402, else it
 * uses the server's free trial (a few answers per IP address).
 *
 * The wallet only signs a payment that is USDC on Base, goes to the desk's own address, costs at most
 * `maxPriceUsd` and fits in what is left of `budgetUsd`.
 */
export class DataDeskClient {
  readonly maxPriceUsd: number;
  private readonly token?: string;
  private readonly key?: string;
  private readonly baseUrl: string;
  private readonly timeoutMs: number;
  private readonly userAgent: string;
  private readonly fetch: typeof globalThis.fetch;
  // Amounts are whole micro-dollars, so sums stay exact.
  private readonly budget: number;
  private signed = 0;
  private payer?: x402HTTPClient;
  private feeds?: { at: number; list: Feed[] };

  constructor(options: DataDeskOptions = {}) {
    const env = globalThis.process?.env ?? {};
    this.token = options.token || env.AGENT_DATA_DESK_TOKEN || undefined;
    this.key = options.privateKey || env.X402_PRIVATE_KEY || undefined;
    this.maxPriceUsd = options.maxPriceUsd ?? 0.05;
    this.budget = Math.round((options.budgetUsd ?? 1) * 1e6);
    this.baseUrl = (options.baseUrl ?? BASE_URL).replace(/\/$/, "");
    this.timeoutMs = options.timeoutMs ?? 30_000;
    this.userAgent = `add-${options.source ?? "js"}/${VERSION}`;
    this.fetch = options.fetch ?? globalThis.fetch;
  }

  /** Total of the wallet payments signed by this client. An upper bound: failed answers are not charged. */
  get signedUsd(): number {
    return this.signed / 1e6;
  }

  /** Every feed with its price and parameters. Free, and cached for an hour. */
  async catalogue(): Promise<Feed[]> {
    if (!this.feeds || Date.now() - this.feeds.at > CATALOGUE_TTL_MS) {
      const { status, body } = await this.send("/v1/feeds", {}, {});
      if (status !== 200) throw new DataDeskError(`The catalogue is unavailable (HTTP ${status}). Try again later.`);
      this.feeds = { at: Date.now(), list: body.endpoints as Feed[] };
    }
    return this.feeds.list;
  }

  /** The full answer of one feed: `data` plus cache age, receipt and metadata. */
  async get(path: string, params: Record<string, unknown> = {}): Promise<FeedAnswer> {
    if (!FEED_PATH.test(path)) {
      throw new DataDeskError(`Not a feed path: ${JSON.stringify(path)}. Use a path from the catalogue, such as /v1/fx.`);
    }
    let reply: Reply;
    if (this.token) {
      await this.checkListedPrice(path);
      reply = await this.send(path, params, { Authorization: `Bearer ${this.token}` });
    } else if (this.key) {
      reply = await this.send(path, params, {});
      if (reply.status === 402) {
        throwIfBadQuery(reply);
        reply = await this.send(path, params, await this.sign(reply));
      }
    } else {
      reply = await this.send(path, params, { "X-Trial": "1" });
    }
    if (reply.status === 200) return reply.body as FeedAnswer;
    throwIfBadQuery(reply);
    throw this.error(reply);
  }

  /**
   * Check for free whether a market signal changed since `since` (unix seconds). Never pays. `changed` is true, false,
   * or null when the server does not know. Works only for the few feeds that the server
   * supports, without parameters.
   */
  async changed(path: string, since: number): Promise<{ changed: boolean | null; [key: string]: unknown }> {
    const reply = await this.send("/v1/changed", { feed: path, since: Math.trunc(since) }, {});
    if (reply.status === 404) {
      throw new DataDeskError("The free change check is not available yet. Whether the signal changed is unknown.");
    }
    if (reply.status !== 200) throw this.error(reply);
    return reply.body as { changed: boolean | null };
  }

  /**
   * Check a token for red flags with the free checker. Never pays, and works without a wallet or token. The answer has
   * `decision`, `reason` and `trade_test`, the result of a simulated buy and sale. New checks are limited to a few per
   * hour for each IP address.
   */
  async freeCheck(token: string, chain = "base"): Promise<Record<string, unknown>> {
    const call = { name: "check_token_or_pool", arguments: { token, chain } };
    const reply = await this.send("/mcp", { src: "a" }, {}, { jsonrpc: "2.0", id: 1, method: "tools/call", params: call });
    if (reply.status !== 200) throw this.error(reply);
    const { result, error } = reply.body as {
      result?: { isError?: boolean; content?: { text?: string }[] };
      error?: { message?: string };
    };
    const text = result?.content?.[0]?.text ?? "";
    let answer: unknown;
    try {
      answer = result?.isError ? undefined : JSON.parse(text);
    } catch {
      answer = undefined;
    }
    if (typeof answer !== "object" || answer === null) {
      throw new DataDeskError(`The free check failed: ${(error?.message || text || "no details").slice(0, 300)}`);
    }
    return answer as Record<string, unknown>;
  }

  private async send(
    path: string,
    params: Record<string, unknown>,
    headers: Record<string, string>,
    json?: unknown,
  ): Promise<Reply> {
    const url = new URL(this.baseUrl + path);
    for (const [name, value] of Object.entries(params)) {
      if (value !== undefined && value !== null && value !== "") url.searchParams.set(name, String(value));
    }
    let response: Response;
    let text: string;
    try {
      response = await this.fetch(url, {
        ...(json === undefined ? {} : { method: "POST", body: JSON.stringify(json) }),
        headers: {
          "User-Agent": this.userAgent,
          Accept: "application/json",
          ...(json === undefined ? {} : { "Content-Type": "application/json" }),
          ...headers,
        },
        // A token or signed payment must never travel to another host.
        redirect: "manual",
        signal: AbortSignal.timeout(this.timeoutMs),
      });
      text = await response.text();
    } catch (error) {
      throw new DataDeskError("Could not reach the data server. Try again later.", { cause: error });
    }
    let body: unknown;
    try {
      body = JSON.parse(text);
    } catch {
      body = undefined;
    }
    if (typeof body !== "object" || body === null) {
      if (response.ok) throw new DataDeskError("The data server sent an unreadable answer.");
      body = {};
    }
    return { status: response.status, headers: response.headers, body: body as Record<string, unknown> };
  }

  private error({ status, body }: Reply): DataDeskError {
    const message = String(body.error ?? "no details").slice(0, 300);
    if (status === 422 && body.free_check) return new NotSoldError(message);
    if (status !== 402) return new DataDeskError(`HTTP ${status}: ${message}`);
    if (this.token || this.key) return new DataDeskError(`The payment was not accepted: ${message}`);
    return new DataDeskError(
      `${message}. To continue, set X402_PRIVATE_KEY (a small hot wallet with USDC on Base) or ` +
        "AGENT_DATA_DESK_TOKEN (prepaid, see /v1/credit).",
    );
  }

  private async checkListedPrice(path: string): Promise<void> {
    const feed = (await this.catalogue()).find((entry) => entry.path === path);
    if (feed && feed.price_usd > this.maxPriceUsd) throw this.tooExpensive(feed.price_usd);
  }

  private tooExpensive(priceUsd: number): DataDeskError {
    return new DataDeskError(`This call costs $${priceUsd}, above the $${this.maxPriceUsd} limit per call.`);
  }

  /** Sign the payment asked for in `reply` and return its headers, if it passes every limit. */
  private async sign(reply: Reply): Promise<Record<string, string>> {
    const payer = this.getPayer();
    let required: ReturnType<x402HTTPClient["getPaymentRequiredResponse"]>;
    try {
      required = payer.getPaymentRequiredResponse((name) => reply.headers.get(name));
    } catch (error) {
      throw new DataDeskError("The server sent an unreadable payment request. Nothing was signed.", { cause: error });
    }
    const option = required.accepts.find(
      (entry) =>
        entry.scheme === "exact" &&
        entry.network === NETWORK &&
        entry.asset.toLowerCase() === USDC &&
        entry.payTo.toLowerCase() === PAY_TO,
    );
    if (!option) throw new DataDeskError("The server asked for a payment this client does not trust. Nothing was signed.");
    const price = Number(option.amount);
    if (!Number.isSafeInteger(price) || price <= 0 || price > Math.round(this.maxPriceUsd * 1e6)) {
      throw this.tooExpensive(price / 1e6);
    }
    if (this.signed + price > this.budget) {
      throw new DataDeskError(
        `This call costs $${price / 1e6}, but only $${(this.budget - this.signed) / 1e6} is left of the ` +
          `$${this.budget / 1e6} budget.`,
      );
    }
    // Reserve before the first await, so parallel calls cannot pass the budget together.
    this.signed += price;
    try {
      const payload = await payer.createPaymentPayload({ ...required, accepts: [option] });
      return payer.encodePaymentSignatureHeader(payload);
    } catch (error) {
      this.signed -= price;
      throw new DataDeskError("Could not sign the payment.", { cause: error });
    }
  }

  private getPayer(): x402HTTPClient {
    if (!this.payer) {
      let account: ReturnType<typeof privateKeyToAccount>;
      try {
        account = privateKeyToAccount(this.key as `0x${string}`);
      } catch {
        // The original error can contain the key, so it is not passed on.
        throw new DataDeskError("X402_PRIVATE_KEY is not a valid private key.");
      }
      this.payer = new x402HTTPClient(new x402Client().register(NETWORK, new ExactEvmScheme(account)));
    }
    return this.payer;
  }
}

interface Reply {
  status: number;
  headers: Headers;
  body: Record<string, unknown>;
}

/** The server reports a wrong parameter inside its 402; paying would not fix it. */
function throwIfBadQuery({ status, body }: Reply): void {
  const message = String(body.error ?? "");
  if (status === 402 && message.startsWith("Invalid query")) throw new DataDeskError(message.slice(0, 300));
}
