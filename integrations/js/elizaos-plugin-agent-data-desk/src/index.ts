import type { Action, ActionParameter, ActionParameterSchema, IAgentRuntime, Plugin } from "@elizaos/core";
import { DataDeskClient, type ToolDefinition, toolDefinitions } from "agent-data-desk";
import { z } from "zod";

// One client per agent, so that all its actions share one budget.
const clients = new WeakMap<IAgentRuntime, DataDeskClient>();

function clientFor(runtime: IAgentRuntime): DataDeskClient {
  let client = clients.get(runtime);
  if (!client) {
    const text = (key: string) => String(runtime.getSetting(key) ?? "") || undefined;
    const amount = (key: string) => {
      const value = text(key);
      if (value === undefined) return undefined;
      const number = Number(value);
      if (!(number >= 0)) throw new Error(`${key} must be a number of dollars, got "${value}"`);
      return number;
    };
    client = new DataDeskClient({
      privateKey: text("X402_PRIVATE_KEY"),
      token: text("AGENT_DATA_DESK_TOKEN"),
      maxPriceUsd: amount("AGENT_DATA_DESK_MAX_PRICE_USD"),
      budgetUsd: amount("AGENT_DATA_DESK_BUDGET_USD"),
      source: "elizaos",
    });
    clients.set(runtime, client);
  }
  return client;
}

function parametersOf(definition: ToolDefinition): ActionParameter[] {
  const schema = z.toJSONSchema(definition.inputSchema, { io: "input" });
  return Object.entries(schema.properties ?? {}).map(([name, property]) => {
    const { description = "", ...rest } = property as { description?: string };
    return {
      name,
      description,
      required: schema.required?.includes(name) ?? false,
      schema: rest as ActionParameterSchema,
    };
  });
}

function toAction(definition: ToolDefinition): Action {
  return {
    name: definition.name.toUpperCase(),
    description: definition.description,
    parameters: parametersOf(definition),
    egress: ["strawberryking.synology.me"],
    validate: async () => true,
    handler: async (runtime, _message, _state, options) => {
      const result = (await definition.run(clientFor(runtime), options?.parameters)) as Record<string, unknown>;
      return {
        success: !("error" in result),
        text: JSON.stringify(result),
        data: { result: result as never },
        ...("error" in result && { error: String(result.error) }),
      };
    },
  };
}

export const agentDataDeskPlugin: Plugin = {
  name: "agent-data-desk",
  packageName: "elizaos-plugin-agent-data-desk",
  description: "Market, risk, energy and security data for agents, paid per call over x402. First answers are free.",
  actions: toolDefinitions.map(toAction),
};

export default agentDataDeskPlugin;
