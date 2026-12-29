// The browser demo's stand-in for ../api: the same calls, answered from JSON files saved from a real
// run on a made-up list (demo/web/capture.py). Nothing here goes over the network. A run plays the saved
// answers back, cell by cell, and spends nothing. Reviews and runs are kept in memory, so a reload starts
// again. vite.config.ts swaps this in when DEMO=1.
import type * as Real from "../api";
import workspaceFile from "./answers/workspace.json";
import specFile from "./answers/spec.json";
import fullFile from "./answers/full.json";
import sendFile from "./answers/send.json";
import runsFile from "./answers/runs.json";

const copy = <T>(value: unknown): T => structuredClone(value) as T;
const workspace = copy<Real.Workspace>(workspaceFile);
const runs = copy<Record<string, Real.RunData>>(runsFile);

/** What a switched-off button says; Demo.tsx shows it with the link. */
export const OFF = "In the demo this is switched off.";
const tell = () => window.dispatchEvent(new Event("listmason:off"));
/** For a button in a window that waits for an answer: it gets one. */
const refuse = <T>(): Promise<T> => { tell(); return Promise.reject(new Error(OFF)); };
/** For a button that would only repeat the message in a corner: the message is enough. */
const hush = <T>(): Promise<T> => { tell(); return new Promise<T>(() => {}); };

const runOf = (run: string) => runs[run] ?? runs[workspace.tables[0].runs[0].id];

export const getWorkspace: typeof Real.getWorkspace = async () => copy(workspace);
export const getRun: typeof Real.getRun = async (_table, run) => copy(runOf(run));
export const getSpec: typeof Real.getSpec = async () => copy(specFile);

// ---------------------------------------------------------------------------
// A run, played back from the saved one
// ---------------------------------------------------------------------------

type Mode = "sample" | "run";
/** One cell of the run being played: when it lands, in milliseconds from the start. */
interface Beat { row: number; column: string; cell: Real.Cell; at: number }
interface Play { mode: Mode; picked: boolean; started: number; ends: number; rows: number[]; beats: Beat[]; stopped: number; run: string }

const saved = copy<Record<string, Real.RunData>>(runsFile);
const savedOf = (mode: Mode) => Object.values(saved).find((r) => r.summary.mode === mode)!;
const whole = savedOf("run");
const headers = whole.inputs;
const cellKey = (row: number, column: string) => `${row}:${column}`;
const sampled = savedOf("sample").rows.flatMap((r) => Object.keys(r.cells).map((c) => cellKey(r.row, c)));
/** The cells a full run does not pay for again: the sample's, and those a stopped run finished. A finished run is forgotten, so the next one has something to show. */
let remembered = new Set(sampled);
let play: Play | null = null;
let goOn = ""; // the sample a go was given on
let cap = fullFile.max_usd;
let limits: Real.Credits = Object.fromEntries((fullFile as Real.FullPlan).credits!.map((c) => [c.provider, c.limit]));
/** Each provider's credits on their own, over these cells or columns. */
const used = (parts: { credits?: Real.Credits }[]) => {
  const sum: Real.Credits = {};
  for (const { credits } of parts) for (const [p, n] of Object.entries(credits ?? {})) sum[p] = Math.round(((sum[p] ?? 0) + n) * 100) / 100;
  return sum;
};

const elapsed = (p: Play) => (p.stopped || Date.now()) - p.started;
const landed = (p: Play) => p.beats.filter((b) => b.at <= elapsed(p));
const over = (p: Play) => p.stopped > 0 || elapsed(p) >= p.ends;

const jobOf = (p: Play): Real.Job => ({ state: p.run ? "done" : "running", by: "app", mode: p.mode, started: p.started / 1000, seconds: Math.round(elapsed(p) / 1000),
  ...(p.run && { run: p.run, status: runs[p.run].summary.status, cost: runs[p.run].summary.cost_usd }) });

/** Column by column, as the real run goes. A remembered or a skipped cell takes no time. */
function start(mode: Mode, rows: number[], picked: boolean, fromMemory: (row: number, column: string) => boolean): { job: Real.Job } {
  if (play && !play.run) throw new Error("This table is running already");
  const beats = whole.steps.flatMap(({ name }) => whole.rows.filter((r) => rows.includes(r.row)).map((r): Beat & { slow: boolean } => {
    const cell = r.cells[name], cached = cell.status === "ok" && fromMemory(r.row, name);
    return { row: r.row, column: name, cell: cached ? { ...cell, cached, cost: 0, credits: {} } : cell, at: 0, slow: !cached && cell.status !== "skipped" };
  }));
  const slow = beats.filter((b) => b.slow).length;
  const each = Math.min(14_000, Math.max(1_500, slow * 260)) / Math.max(1, slow);
  let at = 500;
  for (const b of beats) { if (b.slow) at += each; b.at = at; }
  play = { mode, picked, started: Date.now(), ends: at + 300, rows, beats, stopped: 0, run: "" };
  return { job: jobOf(play) };
}

/** The played cells as a run of its own, at the top of the table's list of runs. */
function finish(p: Play) {
  const now = new Date(p.started), two = (n: number) => String(n).padStart(2, "0");
  p.run = `${now.getFullYear()}${two(now.getMonth() + 1)}${two(now.getDate())}-${two(now.getHours())}${two(now.getMinutes())}${two(now.getSeconds())}-${p.mode}`;
  const done = new Map(landed(p).map((b) => [cellKey(b.row, b.column), b.cell]));
  const data = copy<Real.RunData>(whole);
  data.run = p.run;
  data.rows = data.rows.filter((r) => p.rows.includes(r.row)).map((r) => {
    for (const { name } of data.steps) {
      const cell = done.get(cellKey(r.row, name));
      if (cell) { r.cells[name] = copy(cell); continue; }
      r.cells[name] = { ...r.cells[name], value: "", fields: {}, status: "not_run", error: "", source: "", cost: 0, credits: {}, cached: false, ms: null, chars: null, tried: null };
      for (const out of data.outputs) if (out === name || out.startsWith(`${name}_`)) r.inputs[out] = "";
    }
    return { ...r, decision: "", note: "", edited: null };
  });
  for (const step of data.steps) {
    const cells = data.rows.map((r) => r.cells[step.name]);
    const count = (status: string) => cells.filter((c) => c.status === status).length;
    step.stats = { ...step.stats, ok: count("ok"), empty: count("empty"), skipped: count("skipped"), error: count("error"), not_run: count("not_run"),
      cached: cells.filter((c) => c.cached).length, fill_rate: count("ok") / cells.length, cost_usd: cells.reduce((sum, c) => sum + c.cost, 0), credits: used(cells),
      flags: (step.stats.flags ?? []).map(({ flag }) => ({ flag, count: cells.filter((c) => (c.fields.flags ?? "").includes(flag)).length })).filter((f) => f.count) };
  }
  const cost = data.steps.reduce((sum, s) => sum + (s.stats.cost_usd ?? 0), 0);
  const status = p.stopped ? "stopped" : "complete";
  data.summary = { ...savedOf(p.mode).summary, status, started: now.toISOString(), rows_processed: data.rows.length, cost_usd: cost, max_usd: cap,
    credits: used(data.steps.map((s) => s.stats)), credit_limits: p.mode === "run" ? limits : {} };
  runs[p.run] = data;
  const table = workspace.tables[0];
  table.runs.unshift({ id: p.run, mode: p.mode, status, started: data.summary.started, rows: data.rows.length, rows_in_list: data.summary.rows_in_list,
    cost_usd: cost, list: data.list, reviewed: false, picked: p.picked });
  table.latest = data.summary.started;
  if (p.mode === "run") remembered = new Set(p.stopped ? [...remembered, ...done.keys()] : sampled);
  // Demo.tsx says thank you after a run that was left to finish.
  if (!p.stopped) window.dispatchEvent(new Event("listmason:ran"));
}

export const startSample: typeof Real.startSample = async () => start("sample", savedOf("sample").rows.map((r) => r.row), false, () => false);
export const rerunCells: typeof Real.rerunCells = async (_table, rows, columns) => start("sample", rows, true, (_row, column) => !columns.includes(column));
export const startFull: typeof Real.startFull = async (_table, body) => {
  if (body.go) goOn = latestSample().id;
  if (body.max_usd) cap = body.max_usd;
  if (body.credits) limits = { ...limits, ...body.credits };
  return start("run", whole.rows.map((r) => r.row), false, (row, column) => remembered.has(cellKey(row, column)));
};
export const stopRun: typeof Real.stopRun = async () => {
  if (!play || play.run) throw new Error("Nothing is running on this table");
  if (!over(play)) play.stopped = Date.now();
  return { job: jobOf(play) };
};
export const getJob: typeof Real.getJob = async () => {
  if (play && !play.run && over(play)) finish(play);
  return { job: play && jobOf(play) };
};
export const getWatch: typeof Real.getWatch = async () => ({ running: play && !play.run ? [whole.table] : [], stamp: "demo" });
export const getLive: typeof Real.getLive = async () => {
  if (!play) return { columns: [], rows: [], done: true, cells_done: 0, cost: 0 };
  const { rows, beats, run } = play, done = landed(play);
  const columns = whole.steps.map(({ name, type }) => ({ name, type }));
  return {
    columns, done: !!run, cells_done: done.length, total_cells: beats.length, total_rows: rows.length, max_usd: cap,
    cost: done.reduce((sum, b) => sum + b.cell.cost, 0),
    credits: used(done.map((b) => b.cell)), credit_limits: play.mode === "run" ? limits : {}, credit_names: whole.summary.credit_names ?? {},
    column: done.length ? done[done.length - 1].column : columns[0].name,
    column_done: Object.fromEntries(columns.map((c) => [c.name, done.filter((b) => b.column === c.name).length])),
    rows: whole.rows.filter((r) => rows.includes(r.row)).map((r) => ({
      row: r.row, inputs: Object.fromEntries(headers.map((h) => [h, r.inputs[h]])),
      cells: Object.fromEntries(done.filter((b) => b.row === r.row).map((b) => [b.column, copy<Real.Cell>(b.cell)])),
    })),
  };
};

const plain = (text: string) => text.split(/\s+/).filter(Boolean).join(" ");

export const saveReview: typeof Real.saveReview = async (_table, run, change) => {
  const data = runOf(run);
  const picked = "rows" in change ? change.rows : [change.row];
  for (const row of data.rows.filter((r) => picked.includes(r.row))) {
    if (change.decision !== undefined) row.decision = change.decision;
    if ("rows" in change) continue;
    if (change.note !== undefined) row.note = change.note;
    // The reviewer's text counts as an edit only when it differs from the run's own.
    if (change.text !== undefined) row.edited = plain(change.text) === plain(row.inputs[data.edit_column ?? ""] ?? "") ? null : change.text;
  }
  const info = workspace.tables[0].runs.find((r) => r.id === data.run);
  if (info) info.reviewed = true;
  const count = (d: string) => data.rows.filter((r) => r.decision === d).length;
  return { approved: count("approve"), rejected: count("reject"), undecided: count("") };
};

// The run as the review left it, the way the server's export reads it.
function resultRows(data: Real.RunData, filled: string, skipRejected: boolean) {
  const column = data.edit_column;
  return data.rows.flatMap((row) => {
    const values = { ...row.inputs };
    if (column && row.edited !== null) values[column] = row.edited;
    if (column && row.decision === "reject") {
      if (skipRejected) return [];
      if (row.edited === null) values[column] = "";
    }
    return filled && !(values[filled] ?? "").trim() ? [] : [values];
  });
}

// The server names the file it sends; here the link is named as it is clicked.
let fileName = "";
document.addEventListener("click", (e) => { if (e.target instanceof HTMLAnchorElement && e.target.href.startsWith("blob:")) e.target.download = fileName; }, true);

/** The CSV is made here, in the page, from the made-up rows. */
export const downloadUrl: typeof Real.downloadUrl = (table, run, columns, filled, skipRejected) => {
  fileName = `${table}-${run}.csv`;
  const cell = (v: string) => (/[",\r\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);
  const lines = [columns, ...resultRows(runOf(run), filled, skipRejected).map((r) => columns.map((c) => r[c] ?? ""))];
  const url = URL.createObjectURL(new Blob([lines.map((l) => l.map(cell).join(",")).join("\r\n") + "\r\n"], { type: "text/csv" }));
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
  return url;
};

const latestSample = () => workspace.tables[0].runs.find((r) => r.mode === "sample" && !r.picked && r.status === "complete")!;

export const getFull: typeof Real.getFull = async () => {
  const { id, rows, cost_usd, started } = latestSample();
  const count = (d: string) => runs[id].rows.filter((r) => r.decision === d).length;
  return { ...copy<Real.FullPlan>(fullFile), max_usd: cap, credits: (copy(fullFile) as Real.FullPlan).credits!.map((c) => ({ ...c, limit: limits[c.provider] })), verdict: goOn === id ? "go" : null,
    sample: { run: id, rows, cost_usd, started, approved: count("approve"), rejected: count("reject") } };
};

/** The send window opens on a made-up account and counts the rows as they are reviewed; its button is off. */
export const sendPlan: typeof Real.sendPlan = async (_table, body) => {
  const plan = copy<Real.SendPlan>(sendFile);
  Object.assign(plan, Object.fromEntries(Object.entries(body).filter(([, v]) => v !== undefined && v !== "")));
  const data = runOf(plan.run);
  const used = [...plan.variables, ...Object.values(plan.map)];
  plan.blanked = 0;
  // As the server does: a row whose text was blanked waits until somebody writes it, or approves it.
  const rows = data.rows.flatMap((row) => {
    const [values] = resultRows({ ...data, rows: [row] }, "", true);
    if (!values || !Object.entries(plan.where).every(([k, allowed]) => allowed.includes((values[k] ?? "").trim().toLowerCase()))) return [];
    const blanked = Object.entries(row.cells).filter(([name, c]) => c.status === "empty" && (c.reviewed || c.fields.flags) && !(values[name] ?? "").trim()).map(([name]) => name);
    if (blanked.length && (row.decision !== "approve" || blanked.some((name) => used.includes(name)))) { plan.blanked += 1; return []; }
    return [values];
  });
  const withEmail = rows.filter((r) => (r[plan.map.email ?? "email"] ?? "").trim());
  return { ...plan, rows: withEmail.length, without_email: rows.length - withEmail.length };
};

export const getUpdates: typeof Real.getUpdates = async () => ({ version: "0.1.0b3", on: false, failed: false, newer: "", url: "", welcome: false });
export const setWelcomed: typeof Real.setWelcomed = refuse;
export const switchUpdates: typeof Real.switchUpdates = refuse;
export const revealTable: typeof Real.revealTable = hush;
export const setDedupe: typeof Real.setDedupe = hush;
export const sendRows: typeof Real.sendRows = refuse;
export const saveKey: typeof Real.saveKey = refuse;
export const createTable: typeof Real.createTable = refuse;
export const createFolder: typeof Real.createFolder = refuse;
export const moveTable: typeof Real.moveTable = refuse;
export const changeColumn: typeof Real.changeColumn = (_table, change) => (change.op === "rename" ? hush() : refuse());
