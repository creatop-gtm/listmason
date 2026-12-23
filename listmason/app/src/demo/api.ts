// The browser demo's stand-in for ../api: the same calls, answered from JSON files saved from a real
// run on a made-up list (demo/web/capture.py). Nothing here goes over the network. Reviews are kept in
// memory, so a reload starts again. vite.config.ts swaps this in when DEMO=1.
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
export const getJob: typeof Real.getJob = async () => ({ job: null });
export const getWatch: typeof Real.getWatch = async () => ({ running: [], stamp: "demo" });
export const getLive: typeof Real.getLive = async () => ({ columns: [], rows: [], done: true, cells_done: 0, cost: 0 });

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

export const getFull: typeof Real.getFull = async () => {
  const plan = copy<Real.FullPlan>(fullFile);
  const sample = plan.sample && runs[plan.sample.run];
  if (plan.sample && sample) {
    plan.sample.approved = sample.rows.filter((r) => r.decision === "approve").length;
    plan.sample.rejected = sample.rows.filter((r) => r.decision === "reject").length;
  }
  return plan;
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

export const getUpdates: typeof Real.getUpdates = async () => ({ version: "0.1.0b1", on: false, failed: false, newer: "", url: "", welcome: false });
export const setWelcomed: typeof Real.setWelcomed = refuse;
export const switchUpdates: typeof Real.switchUpdates = refuse;
export const startSample: typeof Real.startSample = hush;
export const rerunCells: typeof Real.rerunCells = hush;
export const stopRun: typeof Real.stopRun = hush;
export const revealTable: typeof Real.revealTable = hush;
export const setDedupe: typeof Real.setDedupe = hush;
export const startFull: typeof Real.startFull = refuse;
export const sendRows: typeof Real.sendRows = refuse;
export const saveKey: typeof Real.saveKey = refuse;
export const createTable: typeof Real.createTable = refuse;
export const createFolder: typeof Real.createFolder = refuse;
export const moveTable: typeof Real.moveTable = refuse;
export const changeColumn: typeof Real.changeColumn = (_table, change) => (change.op === "rename" ? hush() : refuse());
