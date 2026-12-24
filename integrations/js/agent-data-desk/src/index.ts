import type { Tool } from "ai";
import { DataDeskClient, type DataDeskOptions } from "./client.js";
import { toolDefinitions } from "./definitions.js";

export { DataDeskClient, DataDeskError, NotSoldError, type DataDeskOptions, type Feed, type FeedAnswer } from "./client.js";
export { type ToolDefinition, toolDefinitions } from "./definitions.js";

/**
 * The tools for the Vercel AI SDK, ready for `generateText({ tools })`. They share one client, and so one budget.
 */
export function dataDeskTools(options: DataDeskOptions | DataDeskClient = {}): Record<string, Tool> {
  const client = options instanceof DataDeskClient ? options : new DataDeskClient({ source: "ai-sdk", ...options });
  return Object.fromEntries(
    toolDefinitions.map(({ name, description, inputSchema, run }) => [
      name,
      { description, inputSchema, execute: (input: unknown) => run(client, input) } as Tool,
    ]),
  );
}
