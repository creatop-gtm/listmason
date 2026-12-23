// What the table's parts share: names, amounts, and what a cell says.

import type { Cell, Row, RunData, Step } from "./api";

export type Summary = { id: "totals" };
export const TOTALS: Summary[] = [{ id: "totals" }];
export const REVIEW = "__review";
export const ADD = "__add";
export const NUM = "__n";

/** Steps that can cost money: when one cost nothing, its answers came from an earlier run. */
export const PAID = new Set(["ai", "http", "verify", "enrich", "waterfall"]);

export const money = (x: number | null | undefined, digits = 4) => `$${Number(x || 0).toFixed(digits)}`;
export const label = (name: string) => {
  const words = name.replace(/[_-]+/g, " ").trim().replace(/\b(linkedin|url|id|api|ai|csv)\b/gi, (w) => (w.toLowerCase() === "linkedin" ? "LinkedIn" : w.toUpperCase()));
  return words.charAt(0).toUpperCase() + words.slice(1);
};
export const oneLine = (text: string) => text.replace(/[#*_>`]+/g, "").replace(/\s+/g, " ").trim();
export const isJudge = (step: Step) => Array.isArray(step.config.fields) && (step.config.fields as string[]).includes("verdict");

export function checkSource(step: Step): string | null {
  const text = typeof step.config.text === "string" ? step.config.text : "";
  const match = text.match(/^\s*\{\{\s*([\w ]+?)\s*\}\}\s*$/);
  return match ? match[1] : null;
}

export function verdictOf(cell: Cell | undefined): "pass" | "close" | "fail" | null {
  const verdict = (cell?.fields?.verdict || cell?.value || "").toLowerCase();
  if (verdict === "fail") return "fail";
  if (verdict === "pass") return /\bclose\b/i.test(cell?.fields?.reason || "") ? "close" : "pass";
  return null;
}

/** What a cell says, as one string: used for sorting, filtering, and copying. */
export function keyOf(data: RunData, row: Row, key: string): string {
  if (key === NUM) return String(row.row);
  if (key.startsWith("in:")) return row.inputs[key.slice(3)] || "";
  if (key === REVIEW) return row.decision || "undecided";
  const f = fieldKey(key);
  if (f) return String(row.cells[f.step]?.fields?.[f.field] ?? "");
  const step = data.steps.find((s) => s.name === key);
  const cell = row.cells[key];
  if (!step || !cell) return "";
  if (isJudge(step)) return verdictOf(cell) || "skipped";
  if (key === data.edit_column && row.edited) return row.edited;
  if (cell.status === "error") return "error";
  if (cell.status === "skipped") return "skipped";
  if (!cell.value?.trim()) return step.type === "check" && cell.fields?.flags ? `blanked · ${cell.fields.flags}` : "empty";
  return cell.value;
}

export function columnName(data: RunData, key: string): string {
  if (key === REVIEW) return "Your review";
  if (key.startsWith("in:")) return label(key.slice(3));
  const f = fieldKey(key);
  if (f) return `${label(f.step)} · ${label(f.field)}`;
  return label(key);
}

/** A step's extra field shown as its own column: "f:<step>:<field>". */
export const FIELD = "f:";
export function fieldKey(key: string): { step: string; field: string } | null {
  if (!key.startsWith(FIELD)) return null;
  const at = key.indexOf(":", FIELD.length);
  return at < 0 ? null : { step: key.slice(FIELD.length, at), field: key.slice(at + 1) };
}
/** The step a key belongs to: itself, or the step whose field it shows. */
export const stepOf = (key: string) => fieldKey(key)?.step ?? key;

/** The fields a step wrote beside its value, left out when a field only repeats the value. */
export function fieldsOf(data: RunData, step: string): string[] {
  const seen = new Map<string, boolean>();
  for (const row of data.rows) {
    const cell = row.cells[step];
    if (!cell?.fields) continue;
    for (const [name, v] of Object.entries(cell.fields)) {
      if (!String(v ?? "").trim()) { if (!seen.has(name)) seen.set(name, false); continue; }
      seen.set(name, seen.get(name) || String(v).trim() !== (cell.value || "").trim());
    }
  }
  return [...seen].filter(([, differs]) => differs).map(([name]) => name);
}

export type ResultKind = "filled" | "empty" | "skipped" | "error";
/** How a cell came out, for the filters on a column's results. */
export function kindOf(data: RunData, row: Row, key: string): ResultKind {
  if (key.startsWith("in:")) return (row.inputs[key.slice(3)] || "").trim() ? "filled" : "empty";
  if (key === REVIEW) return row.decision ? "filled" : "empty";
  const f = fieldKey(key);
  const cell = row.cells[f ? f.step : key];
  if (!cell || cell.status === "skipped") return "skipped";
  if (cell.status === "error") return "error";
  if (f) return String(cell.fields?.[f.field] ?? "").trim() ? "filled" : "empty";
  if (key === data.edit_column && row.edited) return "filled";
  return cell.value?.trim() ? "filled" : "empty";
}
/** The cells picked: these rows in these columns. Both can have gaps (Cmd or Ctrl and a click), and both are in the order on screen. */
export type CellRange = { cols: string[]; rows: number[] };
const MAC = /Mac/.test(navigator.platform);
/** The key that adds one more to what is picked. On a Mac, Ctrl and a click is a right-click. */
export const ADD_KEY = MAC ? "Cmd" : "Ctrl";
export const addsOne = (e: { metaKey: boolean; ctrlKey: boolean }) => (MAC ? e.metaKey : e.ctrlKey);
export const isRightClick = (e: { ctrlKey: boolean }) => MAC && e.ctrlKey;
export type FilterState = { key: string; value?: string; result?: "filled" | "empty" | "ran" | "error" | "skipped" };
export const RESULT_WORDS: Record<NonNullable<FilterState["result"]>, string> = {
  filled: "has a result", empty: "is empty or not found", ran: "was not skipped", error: "failed", skipped: "was skipped",
};
export function passes(data: RunData, row: Row, filter: FilterState): boolean {
  if (filter.result) {
    const kind = kindOf(data, row, filter.key);
    return filter.result === "ran" ? kind !== "skipped" : kind === filter.result;
  }
  return keyOf(data, row, filter.key) === filter.value;
}
/** An address without the parts every address has. */
export const shortUrl = (text: string) => text.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "");
/** Where a cell's text leads when it is a web address and nothing else, or "". A bare domain counts
 *  only in a column about addresses: elsewhere "data.world" is a name and "J.D." a person. */
export function linkOf(text: string, column = ""): string {
  const value = text.trim();
  if (!value || /[\s@]/.test(value)) return "";
  const full = /^https?:\/\//i.test(value) ? value
    : /^(www\.|([a-z]+\.)?linkedin\.com\/)/i.test(value) || (/(^|[^a-z])(url|link|linkedin|website|site|domain|web|page)s?([^a-z]|$)/i.test(column) && /^([a-z0-9-]+\.)+[a-z]{2,}(:\d+)?([/?#]|$)/i.test(value)) ? `https://${value}` : "";
  try { return full && new URL(full).hostname.includes(".") ? full : ""; } catch { return ""; }
}
/** A lookup's source without its long address: "blitz.best_contact (https://...)" as "blitz.best_contact". */
export const shortSource = (source: string) => source.replace(/\s*\(https?:[^)]*\)/g, "").trim();


/** The two ways a cell goes wrong: the step failed, or a check left it empty because what was
 *  written broke a rule. Skipped, "no", and "not found" are answers, and count as neither. */
export type Trouble = "failed" | "blanked";
export const inTrouble = (cell: Cell | undefined): Trouble | null =>
  cell?.status === "error" ? "failed" : cell && !cell.value?.trim() && cell.fields?.flags ? "blanked" : null;
/** Whether a row still has a cell in this trouble. Approving or rejecting the row settles it. */
export const hasTrouble = (row: Row, kind: Trouble) => !row.decision && Object.values(row.cells).some((c) => inTrouble(c) === kind);

/** Whether a row has something to say yes or no to: the text it signs off, or a draft the check blanked. */
export function toReview(data: RunData, row: Row): boolean {
  const cell = data.edit_column ? row.cells[data.edit_column] : undefined;
  return !!row.edited || !!cell?.value?.trim() || !!cell?.fields?.flags;
}

/** Whether a row holds the words somebody searched for, in the list or in what the run wrote. */
export function matches(row: Row, words: string[]): boolean {
  const text = [...Object.values(row.inputs), ...Object.values(row.cells).map((c) => c.value || ""), row.note, row.edited || ""].join(" ").toLowerCase();
  return words.every((w) => text.includes(w));
}

/** The few short answers an AI step gives (yes and no, high and low), shown as tags; null when it writes prose. */
export function answersOf(data: RunData, step: Step): Set<string> | null {
  if (step.type !== "ai") return null;
  const seen = new Set<string>();
  for (const row of data.rows) {
    const value = row.cells[step.name]?.value?.trim();
    if (!value) continue;
    if (value.length > 22 || value.includes("\n")) return null;
    seen.add(value.toLowerCase());
    if (seen.size > 8) return null;
  }
  return seen.size && (seen.size < 3 || seen.size < data.rows.length / 2) ? seen : null;
}
const GOOD = new Set(["yes", "true", "pass", "fit", "good", "high", "safe", "match", "strong"]);
const BAD = new Set(["fail", "invalid", "bad", "no match"]);
const FAIR = new Set(["maybe", "medium", "partial", "close", "risky", "unsure"]);
export const toneOf = (value: string): "ok" | "no" | "warn" | "skip" => {
  const v = value.trim().toLowerCase();
  return GOOD.has(v) ? "ok" : BAD.has(v) ? "no" : FAIR.has(v) ? "warn" : "skip";
};

export function runLabel(id: string): string {
  const m = id.match(/^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/);
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return m ? `${Number(m[3])} ${months[Number(m[2]) - 1]}, ${m[4]}:${m[5]}` : id;
}
