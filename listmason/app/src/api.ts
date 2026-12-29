// The shapes `listmason open` serves, and the two calls the page makes.

export interface RunInfo {
  id: string;
  mode: string;
  status: string;
  started: string;
  rows: number;
  rows_in_list: number;
  cost_usd: number;
  list: string;
  reviewed: boolean;
  /** A run of rows somebody picked, to ask a few cells again. */
  picked?: boolean;
}

export interface TableInfo {
  name: string;
  spec: string;
  folder: string;
  runs: RunInfo[];
  list: string;
  latest: string;
}

export interface FolderInfo {
  name: string;
  tables: number;
  latest: string;
}

export interface Workspace {
  folder: string;
  name: string;
  tables: TableInfo[];
  folders: FolderInfo[];
}

/** Credits by provider file name, e.g. { fullenrich: 10 }. Two providers' are never added together. */
export type Credits = Record<string, number>;

export interface Cell {
  value: string;
  fields: Record<string, string>;
  status: string;
  error: string;
  source: string;
  cost: number;
  /** What it used of a provider's credits, by provider. */
  credits?: Credits;
  cached: boolean;
  tokens_in?: number | null;
  tokens_out?: number | null;
  ms?: number | null;
  chars?: number | null;
  truncated: boolean;
  reviewed: boolean;
  /** A waterfall's steps and what each said, kept for a miss too. */
  tried?: string[] | null;
}

export interface StepStats {
  ok?: number;
  empty?: number;
  skipped?: number;
  error?: number;
  not_run?: number;
  cached?: number;
  truncated?: number;
  fill_rate?: number;
  cost_usd?: number;
  credits?: Credits;
  flags?: { flag: string; count: number }[];
}

export interface Step {
  name: string;
  type: string;
  kept: boolean;
  model?: string | null;
  provider?: string | null;
  config: Record<string, unknown>;
  /** How a lookup is paid for; "" for any other step. */
  pricing?: "credits" | "plan" | "free" | "";
  stats: StepStats;
}

export interface Row {
  row: number;
  inputs: Record<string, string>;
  cells: Record<string, Cell>;
  decision: string;
  note: string;
  edited: string | null;
}

export interface RunData {
  table: string;
  run: string;
  spec_file: string;
  summary: {
    mode: string;
    status: string;
    started: string;
    rows_processed: number;
    rows_in_list: number;
    cost_usd: number;
    projected_full_cost_usd: number;
    max_usd: number;
    credits?: Credits | null;
    credit_limits?: Credits | null;
    credit_names?: Record<string, string> | null;
    /** The limit that stopped the run: "usd", or a provider. */
    stopped_at?: string | null;
    spec_hash?: string;
  };
  list: string;
  inputs: string[];
  shown_inputs: string[];
  outputs: string[];
  steps: Step[];
  edit_column: string | null;
  rows: Row[];
}

// Every call goes through here, so a server that has stopped says so in plain words.
const fetch = (url: string, init?: RequestInit) => window.fetch(url, init).catch(() => {
  throw new Error("ListMason is not answering. Start it again, then reload this page.");
});

async function asJson<T>(response: Response): Promise<T> {
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) throw new Error(data?.error || `HTTP ${response.status}`);
  return data as T;
}

export const getWorkspace = () => fetch("/api/workspace").then((r) => asJson<Workspace>(r));

export const getRun = (table: string, run: string) =>
  fetch(`/api/run?table=${encodeURIComponent(table)}&run=${encodeURIComponent(run)}`).then((r) => asJson<RunData>(r));

export interface ReviewChange {
  row: number;
  decision?: "" | "approve" | "reject";
  note?: string;
  text?: string;
}

/** One row's change, or one decision for several rows, saved together. */
export const saveReview = (table: string, run: string, change: ReviewChange | { rows: number[]; decision: "" | "approve" | "reject" }) =>
  fetch(`/api/review?table=${encodeURIComponent(table)}&run=${encodeURIComponent(run)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-ListMason": "1" },
    body: JSON.stringify(change),
  }).then((r) => asJson<{ approved: number; rejected: number; undecided: number }>(r));

// ---------------------------------------------------------------------------
// Editing a table's spec, and running it
// ---------------------------------------------------------------------------

export interface SpecColumn {
  name: string;
  type: string;
  config: Record<string, unknown>;
  /** The most one row can use, by the provider's name. */
  credits?: Credits;
  files: Record<string, { path: string; text: string }>;
}

export interface Job {
  state: "running" | "done" | "failed";
  /** Who started it: somebody here in the app, or an agent from the command line. */
  by?: "app" | "agent";
  mode?: "sample" | "run";
  started: number;
  seconds: number;
  run?: string;
  cost?: number;
  status?: string;
  problems?: string[];
}

export interface SpecData {
  table: string;
  spec_file: string;
  spec_hash: string | null;
  list: string;
  list_rows: number;
  headers: string[];
  dedupe: string[];
  duplicates: number;
  max_usd: number;
  sample_rows: number;
  columns: SpecColumn[];
  types: Record<string, string>;
  providers: Record<string, ProviderInfo>;
  jobs: Record<string, JobInfo>;
  debounce_key_set: boolean;
  user_providers_dir: string;
  user_senders_dir: string;
  models: string[];
  job: Job | null;
}

export interface ProviderAction {
  doc: string;
  inputs: string[];
  optional: string[];
  outputs: string[];
  fields: string[];
  /** What one find uses, 0 when the provider is not paid by the credit. */
  credits: number;
  job: string;
  tested: string;
}

export interface ProviderInfo {
  name: string;
  kinds: string[];
  docs: string;
  tested: string;
  key_env: string;
  billing: string;
  pricing: "free" | "plan" | "credits";
  source: "shipped" | "yours";
  cost_per_hit: number;
  key_set: boolean;
  actions: Record<string, ProviderAction>;
}

export interface JobInfo {
  label: string;
  group: string;
  doc: string;
  verify?: boolean;
  waterfall?: boolean;
}

export const getSpec = (table: string) =>
  fetch(`/api/spec?table=${encodeURIComponent(table)}`).then((r) => asJson<SpecData>(r));

export interface ColumnChange {
  op: "update" | "insert" | "delete" | "rename";
  name?: string;
  index?: number;
  column?: Record<string, unknown>;
  files?: Record<string, string>;
}

export async function saveKey(name: string, value: string): Promise<void> {
  const response = await fetch("/api/key", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-ListMason": "1" },
    body: JSON.stringify({ name, value }),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data?.error || `HTTP ${response.status}`);
  }
}

export async function changeColumn(table: string, change: ColumnChange): Promise<void> {
  const response = await fetch(`/api/column?table=${encodeURIComponent(table)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-ListMason": "1" },
    body: JSON.stringify(change),
  });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data?.error || `HTTP ${response.status}`) as Error & { problems?: string[] };
    error.problems = data?.problems;
    throw error;
  }
}

export const startSample = (table: string) =>
  fetch(`/api/sample?table=${encodeURIComponent(table)}`, { method: "POST", headers: { "X-ListMason": "1" } })
    .then((r) => asJson<{ job: Job }>(r));

/** The picked rows run again, with these columns asked afresh instead of read from the cache. */
export const rerunCells = (table: string, rows: number[], columns: string[]) =>
  fetch(`/api/sample?table=${encodeURIComponent(table)}`, {
    method: "POST", headers: { "Content-Type": "application/json", "X-ListMason": "1" },
    body: JSON.stringify({ rows, refresh: columns }),
  }).then((r) => asJson<{ job: Job }>(r));

export const getJob = (table: string) =>
  fetch(`/api/job?table=${encodeURIComponent(table)}`).then((r) => asJson<{ job: Job | null }>(r));

export interface LiveState {
  columns: { name: string; type: string }[];
  rows: { row: number; inputs: Record<string, string>; cells: Record<string, Cell> }[];
  done: boolean;
  cells_done: number;
  total_cells?: number;
  total_rows?: number;
  cost: number;
  /** The run's cost cap, and the column it is on. */
  max_usd?: number | null;
  credits?: Credits;
  credit_limits?: Credits;
  credit_names?: Record<string, string>;
  column?: string;
  /** How many rows each column has finished, over the whole run. */
  column_done?: Record<string, number>;
  run?: string;
}

/** Which tables are running now, and a stamp that changes when a run or a table is added. */
export const getWatch = () => fetch("/api/watch").then((r) => asJson<{ running: string[]; stamp: string }>(r));

/** Ask the run that is going to stop; it keeps the cells it finished. */
export const stopRun = (table: string) => post(`/api/stop?table=${encodeURIComponent(table)}`, {}).then((r) => asJson<{ job: Job }>(r));

export const getLive = (table: string) =>
  fetch(`/api/live?table=${encodeURIComponent(table)}`).then((r) => asJson<LiveState>(r));

// ---------------------------------------------------------------------------
// A new table, the full run, and the download
// ---------------------------------------------------------------------------

const post = (url: string, body: unknown) =>
  fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-ListMason": "1" }, body: JSON.stringify(body) });

/** This copy's version, and a newer one if the person asked to be told. */
export interface Updates { version: string; on: boolean; failed: boolean; newer: string; url: string; /** True until the first-time window has been closed once on this computer. */ welcome: boolean }

export const getUpdates = () => fetch("/api/updates").then((r) => asJson<Updates>(r));
export const setWelcomed = () => post("/api/welcomed", {}).then((r) => asJson<Updates>(r));
export const switchUpdates = (on: boolean) => post("/api/updates", { on }).then((r) => asJson<Updates>(r));

export const createTable = (name: string, fileName: string, csv: string, folder = "") =>
  post("/api/table", { name, file_name: fileName, csv, folder })
    .then((r) => asJson<{ table: string; list: string; rows: number; headers: string[] }>(r));

export const setDedupe = (table: string, columns: string[]) =>
  post(`/api/dedupe?table=${encodeURIComponent(table)}`, { columns })
    .then((r) => asJson<{ dedupe: string[]; duplicates: number; rows: number }>(r));

export interface SendPlan {
  table: string;
  run: string;
  platform: string;
  platform_name: string;
  tool: { name: string; label: string; campaign: string; contact: string; id_field: string; campaign_hint: string;
    variables_hint: string; notes: string; tested: string; source: string };
  to: string;
  campaign: string;
  variables: string[];
  map: Record<string, string>;
  where: Record<string, string[]>;
  skip_if_in_workspace: boolean;
  profiles: Record<string, string>;
  columns: string[];
  rows: number;
  without_email: number;
  /** Rows held back because a check, or an earlier rejection, blanked their text. */
  blanked: number;
  preview: Record<string, unknown>[];
  target: { workspace: { id: string; name: string }; campaign: { id: string; name: string; status: number; status_name: string };
    fields?: Record<string, string> } | null;
  problem: string;
  sent_before: { at: string; to: string; added: number; summary: string; by: string }[];
}

export interface SendBody {
  run?: string; to?: string; campaign?: string; variables?: string[];
  map?: Record<string, string>; where?: Record<string, string[]>;
}

export const sendPlan = (table: string, body: SendBody) =>
  post(`/api/send/plan?table=${encodeURIComponent(table)}`, body).then((r) => asJson<SendPlan>(r));

export const sendRows = (table: string, body: SendBody) =>
  post(`/api/send?table=${encodeURIComponent(table)}`, { ...body, confirm: true })
    .then((r) => asJson<{ to: string; added: number; summary: string }>(r));

export const createFolder = (name: string) =>
  post("/api/folder", { name }).then((r) => asJson<{ folder: string }>(r));

export const moveTable = (table: string, folder: string) =>
  post("/api/move", { table, folder }).then((r) => asJson<{ table: string; folder: string; spec: string }>(r));

/** Open the table's folder in Finder, File Explorer, or the system's own file manager. */
export const revealTable = (table: string) =>
  post(`/api/reveal?table=${encodeURIComponent(table)}`, {}).then((r) => asJson<{ folder: string }>(r));

export interface PlanCredits {
  provider: string;
  name: string;
  expected: number;
  limit: number;
  default: number;
  /** The table's own limit is under what the sample projects. */
  low: boolean;
  columns: { name: string; each: number }[];
}

export interface FullPlan {
  table: string;
  list: string;
  rows: number | null;
  max_usd: number | null;
  review_required: boolean;
  sample: { run: string; rows: number; cost_usd: number; started: string; approved: number; rejected: number } | null;
  projected_usd: number | null;
  /** What each paid column would cost for the whole list, the dearest first. */
  split: { name: string; usd: number }[];
  /** Each provider paid by the credit: what the sample projects, and where the run stops. */
  credits?: PlanCredits[];
  verdict: string | null;
  ready: boolean;
  reason: string;
  job: Job | null;
}

export const getFull = (table: string) =>
  fetch(`/api/full?table=${encodeURIComponent(table)}`).then((r) => asJson<FullPlan>(r));

export const startFull = (table: string, body: { go?: boolean; max_usd?: number; credits?: Credits }) =>
  post(`/api/full?table=${encodeURIComponent(table)}`, body).then((r) => asJson<{ job: Job }>(r));

export const downloadUrl = (table: string, run: string, columns: string[], filled: string, skipRejected: boolean) =>
  `/api/download?table=${encodeURIComponent(table)}&run=${encodeURIComponent(run)}` +
  `&columns=${encodeURIComponent(JSON.stringify(columns))}&filled=${encodeURIComponent(filled)}&rejected=${skipRejected ? "skip" : "keep"}`;
