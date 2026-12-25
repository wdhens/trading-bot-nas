export interface Parameter { article: string; parameter: string; value: string; condition: string; [k: string]: unknown }
export const SOURCE: string;
export function meta(): Record<string, unknown>;
export function parameters(article?: string | number): Parameter[];
export function find(text: string): Parameter[];
export function table(article: "2.10" | "2.12" | string): string[][];
export function box1Tax(income: number): number;
