import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Tabs } from "@cloudflare/kumo/components/tabs";
import { Toasty } from "@cloudflare/kumo/components/toast";
import { TooltipProvider } from "@cloudflare/kumo/components/tooltip";
import {
  ArrowClockwiseIcon, ArrowLineLeftIcon, ArrowLineRightIcon, ArrowsDownUpIcon, CaretDownIcon, CheckCircleIcon, CheckIcon, ClockCounterClockwiseIcon, ColumnsIcon,
  CopyIcon, CurrencyDollarIcon, CursorTextIcon, DownloadSimpleIcon, EraserIcon, EyeSlashIcon, FlaskIcon, FolderIcon, FolderOpenIcon, FolderPlusIcon, FunnelSimpleIcon, LaptopIcon, MagnifyingGlassIcon,
  PaperPlaneTiltIcon, PencilSimpleIcon, PlayIcon, PlusIcon, PushPinIcon, PushPinSlashIcon, RowsIcon, SelectionSlashIcon, SigmaIcon, SlidersHorizontalIcon,
  SortAscendingIcon, SortDescendingIcon, StopIcon, TableIcon, TrashIcon, WarningCircleIcon, XIcon,
} from "@phosphor-icons/react";
import { changeColumn, getJob, getLive, getRun, getSpec, getUpdates, getWatch, getWorkspace, rerunCells, revealTable, saveReview, setDedupe, setWelcomed, startSample, stopRun, type Credits, type Job, type LiveState, type ReviewChange, type Row, type RunData, type SpecData, type Step, type Updates, type Workspace } from "./api";
import { ColumnEditor } from "./ColumnEditor";
import { AddPicker, JobEditor, ProviderGuide, VerifyEditor, builderFor } from "./ColumnBuilder";
import { DownloadDialog, folderLabel, FullRunDialog, MoveDialog, NewFolderDialog, NewTableDialog, SendDialog, Start, UpdatesDialog, versionWords, WelcomeDialog } from "./Dialogs";
import { Grid, type GridApi } from "./Grid";
import { ADD, checkSource, columnName, couldSpend, creditList, fieldKey, hasTrouble, keyOf, label, matches, money, NUM, passes, RESULT_WORDS, REVIEW, runLabel, stepOf, toReview, type CellRange, type FilterState, type Trouble } from "./lib";
import { NumberTicker } from "./NumberTicker";
import { CellPanel, ColumnPanel } from "./Panels";
import { Ask, Button, cx, DropdownMenu, IconButton, kindOfColumn, kindOfStep, MenuItems, PointMenu, say, toasts, type MenuItem, type MenuState, type Question } from "./ui";

// What this computer calls its file manager. The server runs on the same computer as the page.
const FILES_APP = /Mac/.test(navigator.platform) ? "Finder" : /Win/.test(navigator.platform) ? "File Explorer" : "the file manager";

const USD_LIVE: Intl.NumberFormatOptions = { style: "currency", currency: "USD", currencyDisplay: "narrowSymbol", minimumFractionDigits: 3, maximumFractionDigits: 3 };
const copy = (text: string) => navigator.clipboard.writeText(text);

// The selected cell and its fill handle, as in the app's icon.
const Mark = () => (
  <svg className="appmark" viewBox="0 0 16 16" role="img" aria-label="ListMason"><rect width="16" height="16" rx="3.6" fill="#0C4B46" />
    <path fill="#DFE1DA" d="M3 3h10v5h-2V5H5v6h3v2H3z" /><path fill="#8FE0CB" d="M9 9h4v4H9z" /></svg>
);

/** One applied filter, sort, or choice, with a way to drop it. */
function Chip({ children, clear, title }: { children: React.ReactNode; clear: () => void; title: string }) {
  return <span className="chip">{children}<button type="button" onClick={clear} title={title} aria-label={title}><XIcon weight="bold" /></button></span>;
}

/** A button that opens a menu under itself. */
function MenuButton({ children, items, icon, name, on, className, width }: { children?: React.ReactNode; items: React.ReactNode; icon?: React.ReactNode; name: string; on?: boolean; className?: string; width?: number }) {
  return (
    <DropdownMenu>
      <DropdownMenu.Trigger render={<button type="button" className={cx("tool", on && "on", className)} aria-label={name} title={children ? undefined : name}>{icon}{children}</button>} />
      <DropdownMenu.Content align="start" className="menu" style={width ? { minWidth: width } : undefined}>{items}</DropdownMenu.Content>
    </DropdownMenu>
  );
}

function readHash() {
  const params = new URLSearchParams(location.hash.slice(1));
  return { folder: params.get("folder") || "", table: params.get("table") || "", run: params.get("run") || "" };
}

/** What comes and goes above the table slides open and shut, so the rows under it glide instead of jumping. */
function Slide({ children }: { children: ReactNode }) {
  const on = !!children;
  const last = useRef<ReactNode>(null); // what it showed, kept while it closes
  if (on) last.current = children;
  const [open, setOpen] = useState(false);
  const [there, setThere] = useState(on);
  useEffect(() => {
    if (on) {
      setThere(true);
      let frame = requestAnimationFrame(() => { frame = requestAnimationFrame(() => setOpen(true)); });
      return () => cancelAnimationFrame(frame);
    }
    setOpen(false);
    const timer = setTimeout(() => { last.current = null; setThere(false); }, 380);
    return () => clearTimeout(timer);
  }, [on]);
  return on || there ? <div className={cx("slide", open && "open")} inert={!on}><div>{last.current}</div></div> : null;
}

/** One column's credits over all its cells, by provider. */
function addUp(all: (Credits | undefined)[]): Credits {
  const total: Credits = {};
  for (const one of all) for (const [p, n] of Object.entries(one || {})) total[p] = Math.round(((total[p] || 0) + n) * 100) / 100;
  return total;
}

/** The limit a run stopped at, in dollars or in one provider's credits. */
function stopText(s: RunData["summary"]): string {
  const at = s.stopped_at;
  if (!at || at === "usd") return `${money(s.max_usd, 2)} cap`;
  return `limit of ${(s.credit_limits?.[at] ?? 0).toLocaleString()} ${s.credit_names?.[at] || label(at)} credits`;
}

/** What the run on screen cost: money, then each provider's credits. */
function RunCost({ summary: s }: { summary: RunData["summary"] }) {
  const credits = Object.entries(s.credits || {});
  const paid = !!(s.cost_usd || s.projected_full_cost_usd);
  if (!paid && !credits.length) return <>This run was free</>;
  const perThousand = `about ${money(((s.projected_full_cost_usd || 0) / Math.max(1, s.rows_in_list)) * 1000, 2)} per 1,000 rows`;
  return (
    <span title={[paid ? `AI models: ${perThousand}` : "", ...creditList(s.credits, s.credit_names)].filter(Boolean).join(", ")}>
      {paid && <><b>{money(s.cost_usd, s.cost_usd < 1 ? 3 : 2)}</b> this run{credits.length ? "" : `, ${perThousand}`}</>}
      {credits.slice(0, 2).map(([p, n], i) => <span key={p}>{(paid || i > 0) && " · "}<b>{n.toLocaleString()}</b> {s.credit_names?.[p] || label(p)} credits</span>)}
      {credits.length > 2 && ` · ${credits.length - 2} more`}
    </span>
  );
}

export function App() {
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [data, setData] = useState<RunData | null>(null);
  const [where, setWhere] = useState(readHash);
  const [error, setError] = useState("");
  // Which version this is. The server asks GitHub about a newer one only when the person switched that on.
  const [updates, setUpdates] = useState<Updates | null>(null);
  const [updatesOpen, setUpdatesOpen] = useState(false);
  useEffect(() => {
    const ask = () => { getUpdates().then(setUpdates).catch(() => { /* the button stays away */ }); };
    ask();
    const again = setInterval(ask, 3_600_000); // the app is often left open for days
    return () => clearInterval(again);
  }, []);
  const [selected, setSelected] = useState<{ row: number; col: string } | null>(null);
  const [tab, setTab] = useState<"cell" | "col">("cell");
  const [column, setColumn] = useState<string | null>(null);
  const [totals, setTotals] = useState(true);
  const [search, setSearch] = useState("");
  const [seg, setSeg] = useState<"all" | "todo" | "approve" | "reject">("all");
  const [trouble, setTrouble] = useState<Trouble | null>(null); // only the rows with a cell that failed, or that a check blanked
  const [question, setQuestion] = useState<Question | null>(null);
  // An agent's run is watched as it happens, unless somebody is in the middle of a review.
  const [watching, setWatching] = useState(true);
  const [stopping, setStopping] = useState(false);
  const [fresh, setFresh] = useState<string | null>(null);
  const [running, setRunning] = useState<string[]>([]);
  const stamp = useRef("");
  const [panelOpen, setPanelOpen] = useState(false);
  const [sort, setSort] = useState<{ key: string; dir: 1 | -1; by: "text" | "cost" } | null>(null);
  const [filter, setFilter] = useState<FilterState | null>(null);
  const [range, setRange] = useState<CellRange | null>(null);
  const [fieldsOpen, setFieldsOpen] = useState<string[]>([]);
  const [hidden, setHidden] = useState<string[]>([]);
  const [pinnedSaved, setPinned] = useState<string[] | null>(null);
  const [order, setOrder] = useState<string[]>([]);
  const [rowOrder, setRowOrder] = useState<number[]>([]);
  // While cells are being dragged over, the bar of chips neither comes nor goes: it would
  // move the table under the mouse, and the wrong rows would be picked.
  const [held, setHeld] = useState(false);
  const barShown = useRef(false);
  const grid = useRef<GridApi>({ pickColumn: () => {}, focus: () => false, start: () => {}, follow: () => {} });
  const [menu, setMenu] = useState<MenuState | null>(null);
  const closeMenu = useCallback(() => setMenu(null), []);
  const [spec, setSpec] = useState<SpecData | null>(null);
  const [editing, setEditing] = useState<{ name: string | null; index?: number; presetType?: string } | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [live, setLive] = useState<LiveState | null>(null);
  const [dialog, setDialog] = useState<"new" | "full" | "download" | "folder" | "send" | null>(null);
  const [moving, setMoving] = useState<string | null>(null);
  const askedRun = useRef("");

  const loadSpec = useCallback((): Promise<SpecData | null> => {
    if (!where.table) return Promise.resolve(null);
    return getSpec(where.table).then((s) => { setSpec(s); setJob(s.job?.state === "running" || s.job?.by === "app" ? s.job : null); return s; }).catch(() => { setSpec(null); return null; });
  }, [where.table]);
  useEffect(() => { setEditing(null); loadSpec(); }, [loadSpec]);

  // While a sample runs, ask how it is going; when it is done, show the new run.
  useEffect(() => {
    if (job?.state !== "running") return;
    const timer = setInterval(async () => {
      const { job: next } = await getJob(where.table);
      setJob(next);
      if (next?.state === "done" && next.run) {
        const ws = await getWorkspace();
        setWorkspace(ws);
        if (next.status === "stopped") say("Stopped. The finished cells are kept");
        // Somebody reading an older run stays there, and is told there is a new one.
        if (next.by === "app" || watchingRef.current) location.hash = `table=${encodeURIComponent(where.table)}&run=${encodeURIComponent(next.run)}`;
        else setFresh(next.run);
      }
    }, 1500);
    return () => clearInterval(timer);
  }, [job?.state, where.table]);

  // Every few seconds: is an agent running something, and is there a run or a table this page has not read yet?
  const whereRef = useRef(where);
  whereRef.current = where;
  const watchingRef = useRef(watching);
  watchingRef.current = watching;
  const jobRef = useRef(job);
  jobRef.current = job;
  const reviewing = useRef(false);
  reviewing.current = panelOpen && (!!editing || (tab === "cell" && !!data?.edit_column));
  useEffect(() => {
    let last: string[] = [];
    const tick = async () => {
      try {
        const now = await getWatch();
        setRunning((old) => (old.join() === now.running.join() ? old : now.running));
        const here = whereRef.current.table;
        if (now.running.includes(here) && !last.includes(here) && jobRef.current?.state !== "running") {
          const { job: found } = await getJob(here);
          if (found?.state === "running") { setWatching(!reviewing.current); setFresh(null); setJob(found); }
        }
        last = now.running;
        if (stamp.current && stamp.current !== now.stamp) {
          const ws = await getWorkspace();
          setWorkspace(ws);
          const newest = ws.tables.find((t) => t.name === here)?.runs[0]?.id;
          // A run too quick to be seen going: it is offered, never opened over what is being read.
          if (newest && newest > (whereRef.current.run || "") && jobRef.current?.state !== "running" && !knownRuns.current.has(newest)) setFresh(newest);
        }
        stamp.current = now.stamp;
      } catch { /* the next tick asks again */ }
    };
    tick();
    const timer = setInterval(tick, 2500);
    return () => clearInterval(timer);
  }, []);
  // The runs this page has already shown or been told of.
  const knownRuns = useRef(new Set<string>());
  useEffect(() => { if (where.run) knownRuns.current.add(where.run); if (where.run === fresh) setFresh(null); }, [where.run, fresh]);
  useEffect(() => { setFresh(null); setWatching(true); setSeg("all"); setSearch(""); setTrouble(null); }, [where.table]);
  useEffect(() => { if (job?.state !== "running") setStopping(false); }, [job?.state]);

  // While it runs, the table shows a sample filling in, cell by cell. A full run
  // can be thousands of rows, so for it only the counts come back.
  const fullRun = job?.state === "running" && job.mode === "run";
  useEffect(() => {
    if (job?.state !== "running") { setLive(null); return; }
    let stop = false;
    const tick = async () => { try { const l = await getLive(where.table); if (!stop) setLive(l); } catch { /* next tick */ } };
    tick();
    const timer = setInterval(tick, fullRun ? 2000 : 800);
    return () => { stop = true; clearInterval(timer); };
  }, [job?.state, where.table, fullRun]);

  const liveData = useMemo<RunData | null>(() => {
    if (!live || !spec || !live.rows.length || job?.state !== "running") return null;
    const inputs = Object.keys(live.rows[0].inputs);
    const first = ["company", "company_name", "name", "domain"].find((h) => inputs.includes(h)) || inputs[0];
    const steps = live.columns.map((c) => {
      const config = spec.columns.find((x) => x.name === c.name)?.config || {};
      const cells = live.rows.map((r) => r.cells[c.name]).filter(Boolean);
      const ok = cells.filter((x) => x.status === "ok").length;
      return {
        name: c.name, type: c.type, kept: config.keep !== false, model: (config.model as string) || null,
        provider: (config.provider as string) || null, config,
        stats: { ok, fill_rate: ok / live.rows.length, cost_usd: cells.reduce((sum, x) => sum + (x.cost || 0), 0), credits: addUp(cells.map((x) => x.credits)),
                 cached: cells.filter((x) => x.cached).length },
      };
    });
    return {
      table: spec.table, run: "running", spec_file: spec.spec_file, list: spec.list, inputs, shown_inputs: [first], steps, outputs: [],
      edit_column: null,
      summary: { mode: "sample", status: "running", started: "", rows_processed: live.rows.length, rows_in_list: spec.list_rows,
                 cost_usd: live.cost, projected_full_cost_usd: 0, max_usd: spec.max_usd, credits: live.credits, credit_names: live.credit_names },
      rows: live.rows.map((r) => ({ row: r.row, inputs: r.inputs, cells: r.cells, decision: "", note: "", edited: null })),
    };
  }, [live, spec, job?.state, fullRun]);

  // A table that has not run yet shows its list, with the columns the spec has so far, empty.
  const listData = useMemo<RunData | null>(() => {
    if (!data || data.summary.mode !== "list" || !spec || spec.table !== data.table) return null;
    const steps: Step[] = spec.columns.map((c) => ({
      name: c.name, type: c.type, kept: c.config.keep !== false, model: (c.config.model as string) || null,
      provider: (c.config.provider as string) || null, config: c.config, stats: {},
    }));
    return { ...data, steps };
  }, [data, spec]);
  const onLive = !!liveData && (job?.by === "app" || watching);
  const shown = (onLive ? liveData : null) ?? listData ?? data;

  // A question in the app's own window: the answer, or null for no.
  const ask = (q: Omit<Question, "answer">) => new Promise<string | null>((answer) => setQuestion({ ...q, answer }));

  // `reloaded` is the spec just reloaded after a save: the state still holds the one before it.
  const runSample = async (reloaded?: SpecData | null) => {
    const current = reloaded || spec;
    if (!current) return;
    if (!current.columns.length) { say("Add a column first", true); return; }
    const rows = Math.min(current.sample_rows, current.list_rows);
    const could = couldSpend(current.columns, rows, current.max_usd);
    const yes = await ask({ title: `Run a sample of ${rows.toLocaleString()} rows?`, yes: "Run sample",
      body: `From ${current.list}. ${could ? `It can ${could}. Cells that have not changed are remembered and cost nothing.` : "No column in this table costs money or credits."}` });
    if (yes === null) return;
    try {
      const { job: started } = await startSample(current.table);
      setJob(started);
    } catch (e) {
      say(`Could not start: ${(e as Error).message}`, true);
    }
  };

  // Hidden and pinned columns are remembered per table, in this browser.
  useEffect(() => {
    if (!where.table) return;
    try {
      const saved = JSON.parse(localStorage.getItem(`listmason:view:${where.table}`) || "{}");
      setHidden(Array.isArray(saved.hidden) ? saved.hidden : []);
      setPinned(Array.isArray(saved.pinned) ? saved.pinned : null);
      setOrder(Array.isArray(saved.order) ? saved.order : []);
      setFieldsOpen(Array.isArray(saved.fields) ? saved.fields : []);
    } catch { setHidden([]); setPinned(null); setOrder([]); setFieldsOpen([]); }
  }, [where.table]);
  // Until the person pins something, the company column is pinned, as in Clay.
  const pinned = pinnedSaved ?? (data?.shown_inputs[0] ? [`in:${data.shown_inputs[0]}`] : []);
  const keepView = (h: string[], p: string[], o: string[] = order, f: string[] = fieldsOpen) => {
    setHidden(h); setPinned(p); setOrder(o); setFieldsOpen(f);
    try { localStorage.setItem(`listmason:view:${where.table}`, JSON.stringify({ hidden: h, pinned: p, order: o, fields: f })); } catch { /* private window */ }
  };
  // A step's fields shown as columns, or folded back into the step.
  const togglePin = (key: string) => keepView(hidden, pinned.includes(key) ? pinned.filter((k) => k !== key) : [...pinned, key]);
  const toggleFields = (step: string) => keepView(hidden, pinned, order, fieldsOpen.includes(step) ? fieldsOpen.filter((s) => s !== step) : [...fieldsOpen, step]);
  // A row order dragged by hand is remembered per run.
  useEffect(() => {
    try { setRowOrder(JSON.parse(localStorage.getItem(`listmason:rows:${where.table}:${where.run}`) || "[]")); } catch { setRowOrder([]); }
  }, [where.table, where.run]);
  const keepRowOrder = (o: number[]) => {
    setRowOrder(o);
    try { localStorage.setItem(`listmason:rows:${where.table}:${where.run}`, JSON.stringify(o)); } catch { /* private window */ }
  };

  useEffect(() => {
    getWorkspace().then(setWorkspace).catch((e) => setError(String(e.message || e)));
    const onHash = () => setWhere(readHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // The folder follows the table shown. With no table named, the folder named, or
  // else the most recent table's; then that folder's most recent table and its latest
  // run. A folder with no tables yet shows empty.
  useEffect(() => {
    if (!workspace) return;
    const known = (f: string) => workspace.folders.some((x) => x.name === f);
    let table = workspace.tables.find((t) => t.name === where.table);
    // A table or a run this tab has not heard of yet (made by the command line since the page
    // loaded): ask again, once, before falling back to what it knows.
    const wanted = `${where.table}:${where.run}`;
    if (where.table && askedRun.current !== wanted && (!table || (where.run && !table.runs.some((r) => r.id === where.run)))) {
      askedRun.current = wanted;
      getWorkspace().then(setWorkspace).catch(() => { /* the fallback below takes over */ });
      return;
    }
    const folder = table ? table.folder : known(where.folder) ? where.folder : (workspace.tables[0]?.folder ?? "");
    if (!table) table = workspace.tables.find((t) => t.folder === folder);
    const name = table?.name || "";
    const run = table ? (table.runs.find((r) => r.id === where.run) || table.runs[0])?.id || "" : "";
    if (name !== where.table || run !== where.run || folder !== where.folder) {
      history.replaceState(null, "", `#folder=${encodeURIComponent(folder)}&table=${encodeURIComponent(name)}&run=${encodeURIComponent(run)}`);
      setWhere({ folder, table: name, run });
    }
  }, [workspace, where]);
  useEffect(() => { if (!where.table) { setData(null); setSpec(null); setJob(null); } }, [where.table]);
  const openFolder = (folder: string) => { location.hash = `folder=${encodeURIComponent(folder)}&table=&run=`; };

  const load = useCallback(() => {
    if (!where.table) return;
    // No run yet: the server sends the table's list in a run's shape.
    return getRun(where.table, where.run).then((d) => { setData(d); setError(""); }).catch((e) => setError(String(e.message || e)));
  }, [where]);

  useEffect(() => {
    setData(null);
    setSelected(null);
    setColumn(null);
    setTab("cell");
    setSort(null);
    setFilter(null);
    setRange(null);
    load();
  }, [load]);

  const flash = (text: string) => say(text);
  const words = useMemo(() => search.trim().toLowerCase().split(/\s+/).filter(Boolean), [search]);

  const viewRows = useMemo(() => {
    if (!data) return [];
    let rows = data.rows;
    if (rowOrder.length) {
      const at = new Map(rowOrder.map((n, i) => [n, i]));
      rows = [...rows].sort((a, b) => (at.get(a.row) ?? 1e9 + a.row) - (at.get(b.row) ?? 1e9 + b.row));
    }
    if (filter) rows = rows.filter((r) => passes(data, r, filter));
    if (seg !== "all") rows = rows.filter((r) => (seg === "todo" ? !r.decision && toReview(data, r) : r.decision === seg));
    if (trouble) rows = rows.filter((r) => hasTrouble(r, trouble));
    if (words.length) rows = rows.filter((r) => matches(r, words));
    if (sort) {
      rows = [...rows].sort((a, b) => {
        if (sort.by === "cost") return ((b.cells[sort.key]?.cost || 0) - (a.cells[sort.key]?.cost || 0)) * sort.dir;
        const x = keyOf(data, a, sort.key), y = keyOf(data, b, sort.key);
        return x.localeCompare(y, undefined, { numeric: true, sensitivity: "base" }) * sort.dir;
      });
    }
    return rows;
  }, [data, filter, sort, rowOrder, seg, trouble, words]);

  const moveRow = (from: number, to: number) => {
    if (from === to) return;
    // Dragging means the person wants this order: start from what is on screen.
    const current = viewRows.map((r) => r.row);
    const all = [...current, ...(data?.rows.map((r) => r.row).filter((n) => !current.includes(n)) || [])];
    const without = all.filter((n) => n !== from);
    without.splice(without.indexOf(to), 0, from);
    setSort(null);
    keepRowOrder(without);
  };

  const moveColumn = (source: string, target: string, keys: string[]) => {
    const list = [...keys];
    const from = list.indexOf(source), to = list.indexOf(target);
    if (from < 0 || to < 0) return;
    list.splice(from, 1);
    list.splice(to, 0, source);
    keepView(hidden, pinned, list);
  };

  const openColumn = (key: string) => { setColumn(key); setTab("col"); setPanelOpen(true); };
  const insertColumn = (index: number) => { setEditing({ name: null, index }); openColumn(ADD); };
  const editCol = (name: string) => { setEditing({ name }); openColumn(name); };

  const addColumn = useCallback(() => { if (spec) { setEditing({ name: null, index: spec.columns.length }); setColumn(ADD); setTab("col"); setPanelOpen(true); } }, [spec]);
  const problemsOf = (e: unknown) => { const err = e as Error & { problems?: string[] }; return (err.problems || [err.message]).join("; "); };
  const renameColumn = async (key: string) => {
    const next = await ask({ title: `Rename ${label(key)}`, ask: key, yes: "Rename", body: "Lowercase letters, digits, and underscores. Columns that read it are changed too." });
    if (!next || next === key || !spec) return;
    try { await changeColumn(spec.table, { op: "rename", name: key, column: { name: next } }); await loadSpec(); flash("Renamed. Run a sample to see it"); }
    catch (e) { say(`Not renamed: ${problemsOf(e)}`, true); }
  };
  const deleteColumn = async (key: string) => {
    if (!spec || await ask({ title: `Delete ${label(key)}?`, yes: "Delete column", danger: true, body: `It leaves ${spec.spec_file}. The version before is kept in the table's history.` }) === null) return;
    try { await changeColumn(spec.table, { op: "delete", name: key }); setPanelOpen(false); await loadSpec(); flash("Column deleted. Run a sample to see the table without it"); }
    catch (e) { say(`Not deleted: ${problemsOf(e)}`, true); }
  };

  // Sorting and filtering by one column: the same choices in its heading's menu and in the bar.
  const sortItems = (key: string): MenuItem[] => [
    { label: "A to Z", icon: SortAscendingIcon, onClick: () => setSort({ key, dir: 1, by: "text" }) },
    { label: "Z to A", icon: SortDescendingIcon, onClick: () => setSort({ key, dir: -1, by: "text" }) },
    ...((data?.steps.find((s) => s.name === key)?.stats?.cost_usd || 0) > 0 ? [{ label: "Highest cost first", icon: CurrencyDollarIcon, onClick: () => setSort({ key, dir: 1 as const, by: "cost" as const }) }] : []),
  ];
  const filterItems = (key: string): MenuItem[] => {
    const step = data?.steps.find((s) => s.name === key);
    return [
      { label: "Has a result", onClick: () => setFilter({ key, result: "filled" }) },
      { label: "Empty or not found", onClick: () => setFilter({ key, result: "empty" }) },
      ...(step || fieldKey(key) ? [{ label: "Not skipped", onClick: () => setFilter({ key, result: "ran" as const }) }] : []),
      ...((step?.stats?.error || 0) > 0 ? [{ label: "Failed", onClick: () => setFilter({ key, result: "error" as const }) }] : []),
      ...(filter ? ["divider" as const, { label: "Show all rows", onClick: () => setFilter(null) }] : []),
    ];
  };

  // Short on purpose: a whole column is picked with Shift and a click on its heading, and a step's
  // other fields open from the small number beside its name.
  const headerMenu = (key: string, x: number, y: number) => {
    if (!data || onLive) return;
    const step = (listData ?? data).steps.find((s) => s.name === key);
    const isPinned = pinned.includes(key);
    const at = spec ? spec.columns.findIndex((c) => c.name === key) : -1;
    const items: MenuItem[] = step && at >= 0 ? [
      { label: "Edit column", icon: PencilSimpleIcon, onClick: () => editCol(key) },
      { label: "Rename", icon: CursorTextIcon, onClick: () => renameColumn(key) },
      { label: "Insert left", icon: ArrowLineLeftIcon, onClick: () => insertColumn(at) },
      { label: "Insert right", icon: ArrowLineRightIcon, onClick: () => insertColumn(at + 1) },
    ] : [{ label: "How this column works", icon: SlidersHorizontalIcon, onClick: () => openColumn(key) }];
    items.push("divider",
      { label: "Filter by this column", icon: FunnelSimpleIcon, items: filterItems(key) },
      { label: "Sort by this column", icon: ArrowsDownUpIcon, items: sortItems(key) },
      "divider",
      { label: "Copy every value", icon: CopyIcon, onClick: () => { copy(viewRows.map((r) => keyOf(data, r, key)).join("\n")); flash(`Copied ${viewRows.length} values`); } },
      { label: isPinned ? "Unpin" : "Pin to the left", icon: isPinned ? PushPinSlashIcon : PushPinIcon, keys: "P", onClick: () => togglePin(key) },
      { label: "Hide", icon: EyeSlashIcon, onClick: () => keepView([...hidden, key], pinned.filter((k) => k !== key)) });
    const header = key.startsWith("in:") ? key.slice(3) : "";
    if (spec && header && spec.headers.includes(header)) {
      const on = spec.dedupe.length === 1 && spec.dedupe[0] === header;
      items.push(on
        ? { label: "Keep duplicate rows", icon: RowsIcon, onClick: () => dedupeBy([]) }
        : { label: "Leave out duplicates by this column", icon: RowsIcon, disabled: job?.state === "running",
            onClick: () => dedupeBy([header]) });
    }
    if (step && at >= 0) items.push("divider", { label: "Delete column", icon: TrashIcon, danger: true, onClick: () => deleteColumn(key) });
    else if (step) items.push("divider", { label: "This column is no longer in the table", disabled: true });
    else if (spec) items.push("divider", { label: "Add a column", icon: PlusIcon, onClick: () => insertColumn(spec.columns.length) });
    setMenu({ x, y, name: columnName(data, key), items });
  };

  // Which columns make a row a duplicate: written to the spec, so every run leaves
  // the repeats out. The list file itself is never changed.
  const dedupeBy = async (columns: string[]) => {
    if (!spec) return;
    try {
      const r = await setDedupe(spec.table, columns);
      await loadSpec();
      await load();
      flash(columns.length
        ? `${r.duplicates} duplicate ${r.duplicates === 1 ? "row" : "rows"} by ${columns[0]} left out`
        : "Duplicate rows kept");
    } catch (e) {
      say(`Not changed: ${(e as Error).message}`, true);
    }
  };

  // Ask a few cells again: the picked rows run with those columns read fresh, not from
  // the cache. It is a small run of its own; the answers are remembered for the next full run.
  const rerunnable = (cols: string[]) => (spec ? [...new Set(cols.map(stepOf))].filter((c) => spec.columns.some((x) => x.name === c)) : []);
  const canRerun = (cols: string[]) => job?.state !== "running" && rerunnable(cols).length > 0;
  const rerun = async (cols: string[], rows: number[]) => {
    const owners = rerunnable(cols);
    if (!spec || !data || !owners.length) return;
    const could = couldSpend(spec.columns.filter((c) => owners.includes(c.name)), rows.length, spec.max_usd);
    const names = owners.length > 1 ? `${owners.slice(0, -1).map(label).join(", ")} and ${label(owners[owners.length - 1])}` : label(owners[0]);
    const cells = rows.length * owners.length;
    const yes = await ask({ title: cells === 1 ? "Run this cell again?" : `Run these ${cells.toLocaleString()} cells again?`, yes: "Run again",
      body: `${names} ${owners.length === 1 ? "is" : "are"} asked afresh for ${rows.length === 1 ? "that row" : `those ${rows.length} rows`}${could ? `, so it can ${could}` : ""}. It shows as a small run of its own, and the next full run uses the new answers for free.` });
    if (yes === null) return;
    try {
      const { job: started } = await rerunCells(spec.table, rows, owners);
      setRange(null);
      setJob(started);
    } catch (e) {
      say(`Could not start: ${(e as Error).message}`, true);
    }
  };

  const rangeCount = range ? range.rows.length * range.cols.length : 0;
  const rangeWhere = () => (data && range ? (range.cols.length === 1 ? `in ${columnName(data, range.cols[0])}` : `in ${range.rows.length.toLocaleString()} ${range.rows.length === 1 ? "row" : "rows"}, ${range.cols.length} columns`) : "");
  const rangeRows = useMemo(() => new Set(range?.rows || []), [range]);
  // Rows that leave the screen leave the pick too: nothing is decided for a row nobody can see.
  useEffect(() => setRange(null), [seg, filter, sort, search, trouble]);
  // Rows on lines and columns under tabs, so a paste into a spreadsheet lands as it looked.
  const rangeText = () => (data && range ? viewRows.filter((r) => rangeRows.has(r.row)).map((r) => range.cols.map((c) => keyOf(data, r, c).replace(/\s+/g, " ")).join("\t")).join("\n") : "");
  const copyRange = () => { if (range) { copy(rangeText()); flash(`Copied ${rangeCount.toLocaleString()} cells`); } };
  // Only when there is a decision among them to take off.
  const anyDecided = (rows: number[]) => { const picked = new Set(rows); return !!data?.rows.some((r) => r.decision && picked.has(r.row)); };
  const decideMany = async (rows: number[], decision: "" | "approve" | "reject") => {
    if (!data) return;
    // A whole column is one key away, so a decision for very many rows is asked about first.
    if (rows.length > 50) {
      const word = decision === "approve" ? "Approve" : decision === "reject" ? "Reject" : "Clear";
      const yes = await ask({ title: `${word} ${rows.length.toLocaleString()} rows?`, yes: word,
        body: decision ? "That is every row in your selection, also the ones you have not looked at. You can clear them again afterwards." : "Approve and reject come off every row in your selection. Your notes stay." });
      if (yes === null) return;
    }
    // Shown at once, as with one row, and let go of: some may just have left the tab on screen.
    const picked = new Set(rows);
    setData({ ...data, rows: data.rows.map((r) => (picked.has(r.row) ? { ...r, decision } : r)) });
    setRange(null);
    try {
      await saveReview(data.table, data.run, { rows, decision });
      flash(`${rows.length} ${rows.length === 1 ? "row" : "rows"} ${decision === "approve" ? "approved" : decision === "reject" ? "rejected" : "back to not reviewed"}`);
    } catch (e) {
      say(`Not saved: ${(e as Error).message}`, true);
      load();
    }
  };
  // With several cells picked, Copy takes them all and Escape lets go of them.
  useEffect(() => {
    if (!range) return;
    const onKey = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement)?.closest?.("input, textarea, select, [contenteditable]");
      if (e.key === "Escape") setRange(null);
      else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "c" && !typing && !window.getSelection()?.toString()) { e.preventDefault(); copyRange(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const cellMenu = (row: Row, key: string, x: number, y: number) => {
    if (!data || onLive) return;
    const picked = range && rangeCount > 1 && (key === NUM || range.cols.includes(key)) && rangeRows.has(row.row) ? range : null;
    if (picked) {
      const many: MenuItem[] = [{ label: `Copy ${rangeCount.toLocaleString()} cells`, icon: CopyIcon, onClick: copyRange }];
      if (canRerun(picked.cols)) many.push({ label: `Run ${rerunnable(picked.cols).length * picked.rows.length === 1 ? "this cell" : `these ${rerunnable(picked.cols).length * picked.rows.length} cells`} again`, icon: ArrowClockwiseIcon, onClick: () => rerun(picked.cols, picked.rows) });
      if (data.edit_column) many.push("divider",
        { label: `Approve ${picked.rows.length === 1 ? "this row" : `these ${picked.rows.length} rows`}`, icon: CheckIcon, keys: "A", onClick: () => decideMany(picked.rows, "approve") },
        { label: `Reject ${picked.rows.length === 1 ? "this row" : `these ${picked.rows.length} rows`}`, icon: XIcon, keys: "R", onClick: () => decideMany(picked.rows, "reject") },
        ...(anyDecided(picked.rows) ? [{ label: "Clear approve and reject", icon: EraserIcon, keys: "C", onClick: () => decideMany(picked.rows, "") }] : []));
      many.push("divider", { label: "Let go of the selection", icon: SelectionSlashIcon, onClick: () => setRange(null) });
      setMenu({ x, y, title: `${rangeCount.toLocaleString()} cells ${rangeWhere()}`, items: many });
      return;
    }
    if (key !== NUM) setSelected({ row: row.row, col: key });
    const text = keyOf(data, row, key);
    const shortValue = text.length > 32 ? `${text.slice(0, 30)}…` : text;
    const items: MenuItem[] = [
      { label: "Copy text", icon: CopyIcon, onClick: () => { copy(text); flash("Copied"); } },
      { label: "Copy the whole row", icon: RowsIcon, onClick: () => {
        const keys = [`in:${data.shown_inputs[0]}`, ...data.steps.map((s) => s.name), ...(data.edit_column ? [REVIEW] : [])];
        copy(keys.map((k) => keyOf(data, row, k).replace(/\s+/g, " ")).join("\t")); flash("Copied the row");
      } },
    ];
    if (data.edit_column) {
      const editStep = data.steps.find((s) => s.name === data.edit_column);
      const draftName = editStep?.type === "check" ? checkSource(editStep) : null;
      const editCell = row.cells[data.edit_column];
      const draft = draftName ? row.cells[draftName]?.value : "";
      items.push("divider",
        { label: row.decision === "approve" ? "Undo approve" : "Approve this row", icon: CheckIcon, keys: row.decision === "approve" ? "C" : "A", onClick: () => save({ row: row.row, decision: row.decision === "approve" ? "" : "approve" }) },
        { label: row.decision === "reject" ? "Undo reject" : "Reject this row", icon: XIcon, keys: row.decision === "reject" ? "C" : "R", onClick: () => save({ row: row.row, decision: row.decision === "reject" ? "" : "reject" }) });
      if (editCell && !editCell.value?.trim() && editCell.fields?.flags && draft && !row.edited) {
        items.push({ label: "Use the draft as written", icon: CheckIcon, onClick: () => save({ row: row.row, text: draft, decision: "approve" }) });
      }
    }
    if (key !== NUM) {
      items.push("divider", { label: `Only rows like this: ${shortValue || "empty"}`, icon: FunnelSimpleIcon, onClick: () => setFilter({ key, value: text }) });
    }
    if (spec && key !== NUM && key !== REVIEW) {
      // The same column actions as the heading's menu, where the hand already is.
      const owner = stepOf(key);
      const at = spec.columns.findIndex((c) => c.name === owner);
      items.push("divider");
      if (at >= 0 && canRerun([key])) items.push({ label: "Run this cell again", icon: ArrowClockwiseIcon, onClick: () => rerun([key], [row.row]) });
      if (at >= 0) items.push({ label: "Edit column", icon: PencilSimpleIcon, onClick: () => editCol(owner) });
      else items.push({ label: "Add a column", icon: PlusIcon, onClick: () => insertColumn(spec.columns.length) });
    }
    setMenu({ x, y, items });
  };

  const go = (table: string, run?: string) => {
    const t = workspace?.tables.find((x) => x.name === table);
    location.hash = `table=${encodeURIComponent(table)}&run=${encodeURIComponent(run || t?.runs[0]?.id || "")}`;
  };

  const save = async (change: ReviewChange) => {
    if (!data) return;
    // The table shows it at once; if the server says no, what was there comes back.
    const { row: number, decision, note, text } = change;
    setData({ ...data, rows: data.rows.map((r) => (r.row !== number ? r : { ...r, ...(decision !== undefined && { decision }), ...(note !== undefined && { note }), ...(text !== undefined && { edited: text }) })) });
    try {
      await saveReview(data.table, data.run, change);
      if (text !== undefined) { await load(); flash("Text saved"); }
    } catch (e) {
      say(`Not saved: ${(e as Error).message}`, true);
      load();
    }
  };

  // Up and down through the rows on screen, from the panel or the keyboard.
  const step = (by: 1 | -1) => {
    const rows = onLive ? liveData!.rows : viewRows;
    const at = rows.findIndex((r) => r.row === selected?.row);
    const next = rows[at + by];
    if (selected && next) setSelected({ ...selected, row: next.row });
  };
  // A and R decide the picked row and move on to the next one still open.
  const decide = (decision: "approve" | "reject") => {
    const row = data?.rows.find((r) => r.row === selected?.row);
    if (!data || !row || !selected) return;
    const undo = row.decision === decision;
    const at = viewRows.findIndex((r) => r.row === row.row);
    const now = undo ? "" : decision;
    const next = undo || row.decision ? undefined : [...viewRows.slice(at + 1), ...viewRows.slice(0, Math.max(at, 0))].find((r) => !r.decision && r.row !== row.row && toReview(data, r));
    decideOne(row, now, next);
  };
  /** Save a row's decision and go on to the next row given. When the decision takes the row off the tab
   *  on screen, the one that takes its place is next, so a key never works on a row that is not shown. */
  const decideOne = (row: Row, decision: "" | "approve" | "reject", next?: Row) => {
    const stays = !(trouble && decision) && (seg === "all" || (seg === "todo" ? !decision : seg === decision));
    const at = viewRows.findIndex((r) => r.row === row.row);
    const to = next ?? (stays ? undefined : viewRows[at + 1] ?? viewRows[at - 1]);
    save({ row: row.row, decision });
    if (selected && to) setSelected({ ...selected, row: to.row });
  };
  const toggleDetails = (row: number, col: string) => {
    if (editing) return; // a column's unsaved settings are never lost to a key
    if (panelOpen) { setPanelOpen(false); return; }
    setSelected({ row, col });
    setColumn(col);
    setTab("cell");
    setPanelOpen(true);
  };
  // A button that goes away with its panel or its bar takes the keyboard with it, to nowhere, and so does
  // a row that leaves the tab once it is decided. The table takes it back.
  useEffect(() => { if (document.activeElement === document.body) grid.current.focus(); }, [panelOpen, range, viewRows, selected]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement;
      // The keyboard is nowhere: the table's own keys start it there, or carry on from the last cell.
      if (el === document.body && !dialog && !question && !menu && shown && (/^(Arrow|Page|Home|End| $)/.test(e.key) || ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "a"))) {
        e.preventDefault();
        if (grid.current.focus()) document.activeElement?.dispatchEvent(new KeyboardEvent("keydown", { key: e.key, code: e.code, shiftKey: e.shiftKey, metaKey: e.metaKey, ctrlKey: e.ctrlKey, altKey: e.altKey, bubbles: true, cancelable: true }));
        else grid.current.start();
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey || dialog || question || menu || editing || el?.closest?.("input, textarea, select, [contenteditable], [role=menu], [role=listbox], [role=dialog]")) return;
      const key = e.key.toLowerCase();
      const word = ({ a: "approve", r: "reject", c: "" } as Record<string, "" | "approve" | "reject">)[key];
      // With several rows picked, A, R, and C are for all of them; else for the row the keyboard is on.
      if (word !== undefined && !onLive && data?.edit_column && range && rangeCount > 1) { e.preventDefault(); if (word || anyDecided(range.rows)) decideMany(range.rows, word); }
      else if (word !== undefined && !onLive && data?.edit_column && selected && (el?.closest?.("[role=gridcell]") || (panelOpen && tab === "cell"))) {
        e.preventDefault();
        if (word) decide(word);
        else { const row = data.rows.find((r) => r.row === selected.row); if (row?.decision) decideOne(row, ""); }
      }
      // P pins the column the keyboard is in, or lets go of it.
      else if (key === "p" && !e.shiftKey && !onLive && data && selected && !hidden.includes(selected.col) && (el?.closest?.("[role=gridcell]") || (panelOpen && tab === "cell"))) {
        e.preventDefault();
        flash(`${pinned.includes(selected.col) ? "Unpinned" : "Pinned"} ${columnName(data, selected.col)}`);
        grid.current.follow();
        togglePin(selected.col);
      }
      else if (panelOpen && selected && !el?.closest?.("[role=grid]") && (key === "arrowdown" || key === "arrowup")) { e.preventDefault(); step(key === "arrowdown" ? 1 : -1); }
      else if (key === "escape" && panelOpen && !range) setPanelOpen(false);
      else if (key === "/") { e.preventDefault(); document.querySelector<HTMLInputElement>(".searchbox input, input.searchbox")?.focus(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const stop = async () => {
    setStopping(true);
    try { await stopRun(where.table); } catch (e) { setStopping(false); say((e as Error).message, true); }
  };

  const table = workspace?.tables.find((t) => t.name === where.table);
  const current = table?.runs.find((r) => r.id === where.run);
  const isRunning = job?.state === "running";
  const isRun = !!data?.run && data.summary.mode !== "list";
  const counts = useMemo(() => {
    const rows = data?.rows || [];
    return { all: rows.length, approve: rows.filter((r) => r.decision === "approve").length, reject: rows.filter((r) => r.decision === "reject").length,
      failed: rows.filter((r) => hasTrouble(r, "failed")).length, blanked: rows.filter((r) => hasTrouble(r, "blanked")).length, todo: data ? rows.filter((r) => !r.decision && toReview(data, r)).length : 0 };
  }, [data]);
  const todo = counts.todo;
  const allKeys = shown ? [...shown.shown_inputs.map((h) => `in:${h}`), ...shown.steps.map((s) => s.name), ...(shown.edit_column ? [REVIEW] : [])] : [];
  const iconOf = (key: string) => {
    if (key === REVIEW) return kindOfColumn("review")[0];
    if (key.startsWith("in:")) return kindOfColumn("input", { header: key.slice(3) })[0];
    const s = shown?.steps.find((x) => x.name === key);
    return s ? kindOfStep(s)[0] : kindOfColumn("input")[0];
  };
  const perColumn = (of: (key: string) => MenuItem[]) => allKeys.map((key) => {
    const Glyph = iconOf(key);
    return <DropdownMenu.Sub key={key}><DropdownMenu.SubTrigger icon={Glyph}>{shown ? columnName(shown, key) : key}</DropdownMenu.SubTrigger><DropdownMenu.SubContent className="menu"><MenuItems items={of(key)} /></DropdownMenu.SubContent></DropdownMenu.Sub>;
  });
  const failed = data ? data.steps.filter((s) => data.rows.some((r) => r.cells[s.name]?.status === "error")).map((s) => s.name) : [];
  const failedRows = data ? data.rows.filter((r) => failed.some((c) => r.cells[c]?.status === "error")).map((r) => r.row) : [];
  const runName = (r: { mode: string; picked?: boolean; rows: number }) => (r.picked ? "Cells run again" : r.mode === "sample" ? "Sample" : "Full run");
  const newRun = fresh ? table?.runs.find((r) => r.id === fresh) : undefined;
  const chips = !!data && !onLive && !!(sort || filter || (range && rangeCount > 1) || (spec && spec.dedupe.length > 0) || (rowOrder.length > 0 && !sort) || trouble || words.length > 0);
  const bar = held ? barShown.current : chips;
  barShown.current = bar;
  const tablesHere = workspace?.tables.filter((t) => t.folder === where.folder) || [];
  const noTables = !!workspace && !where.table;

  const panel = () => {
    if (!shown) return null;
    const close = () => { setPanelOpen(false); setEditing(null); };
    if (tab === "cell") return <CellPanel data={shown} selected={selected} live={onLive} save={save} onStep={step} onClose={close} left={todo}
      onCell={(col) => selected && setSelected({ ...selected, col })} onColumn={(k) => { setColumn(k); setTab("col"); }}
      onRerun={!onLive && selected && canRerun([selected.col]) ? (col, row) => rerun([col], [row]) : undefined} />;
    if (data && spec && editing && (column === ADD || column === editing.name)) {
      const onSaved = async (andRun: boolean) => {
        const name = editing.name;
        setEditing(null);
        setPanelOpen(false);
        const reloaded = await loadSpec();
        flash(name ? "Saved" : "Column added");
        if (andRun) runSample(reloaded);
      };
      const k = `${editing.name}:${editing.index}:${editing.presetType}`;
      const written = spec.columns.find((c) => c.name === editing.name);
      const route = editing.presetType ?? builderFor(spec, written?.type, written?.config);
      const first = (listData ?? data).rows[0];
      const sample: Record<string, string> = first ? { ...first.inputs, ...Object.fromEntries(Object.entries(first.cells).map(([c, v]) => [c, v.value])) } : {};
      const place = Math.min(editing.index ?? spec.columns.length, spec.columns.length);
      const before = place > 0 ? spec.columns[place - 1].name : null;
      const back = !editing.name ? () => setEditing({ ...editing, presetType: undefined }) : undefined;
      if (!editing.name && !editing.presetType) return <AddPicker key={k} spec={spec} before={before} onCancel={close} onPick={(preset) => setEditing({ ...editing, presetType: preset })} />;
      if (route === "guide:provider") return <ProviderGuide key={k} spec={spec} onBack={() => setEditing({ ...editing, presetType: undefined })} onClose={close} />;
      if (route?.startsWith("job:")) return <JobEditor key={k} spec={spec} name={editing.name} index={editing.index} job={route.slice(4)} sample={sample} onSaved={onSaved} onCancel={close} onBack={back} reload={() => { loadSpec(); }} />;
      if (route === "verify") return <VerifyEditor key={k} spec={spec} name={editing.name} index={editing.index} sample={sample} onSaved={onSaved} onCancel={close} onBack={back} reload={() => { loadSpec(); }} />;
      return <ColumnEditor key={k} spec={spec} name={editing.name} index={editing.index} presetType={editing.presetType} onCancel={close} onBack={back} onSaved={onSaved} />;
    }
    return <ColumnPanel data={shown} columnKey={column} onClose={close} onEdit={spec && column && spec.columns.some((c) => c.name === stepOf(column)) && !isRunning ? () => editCol(stepOf(column)) : undefined} />;
  };

  return (
    <Toasty toastManager={toasts}><TooltipProvider>
    <div className="app">
      <header className="top">
        <Mark />
        <MenuButton name="Folders" icon={<FolderIcon />} width={240} items={<>
          <DropdownMenu.Group><DropdownMenu.Label>Folders</DropdownMenu.Label>
          <MenuItems items={(workspace?.folders || []).map((f) => ({ label: `${folderLabel(f.name)}${f.tables ? ` (${f.tables})` : ""}`, icon: FolderIcon, checked: f.name === where.folder, onClick: () => openFolder(f.name) }))} /></DropdownMenu.Group>
          <DropdownMenu.Separator /><DropdownMenu.Item icon={FolderPlusIcon} onClick={() => setDialog("folder")}>New folder</DropdownMenu.Item></>}>
          <span className="crumb">{folderLabel(where.folder)}</span><CaretDownIcon weight="bold" className="caret" />
        </MenuButton>
        {where.table && <><span className="slash">/</span>
          <MenuButton name="This table" icon={<TableIcon />} width={240} items={<>
            <DropdownMenu.Group><DropdownMenu.Label>Tables in this folder</DropdownMenu.Label>
            <MenuItems items={tablesHere.map((t) => ({ label: t.name, icon: TableIcon, checked: t.name === where.table, onClick: () => go(t.name) }))} /></DropdownMenu.Group>
            <DropdownMenu.Separator /><DropdownMenu.Item icon={FolderIcon} disabled={isRunning} onClick={() => setMoving(where.table)}>Move to another folder</DropdownMenu.Item></>}>
            <b className="crumb">{where.table}</b><CaretDownIcon weight="bold" className="caret" />
          </MenuButton>
          <IconButton icon={FolderOpenIcon} label={`Open this table's folder in ${FILES_APP}`} onClick={() => revealTable(where.table).catch((e) => say(String(e.message || e), true))} /></>}
        <span className="sp" />
        {isRun && !onLive && data && <span className="cost"><RunCost summary={data.summary} /></span>}
        {where.table && <>
          <Button size="sm" icon={DownloadSimpleIcon} disabled={!isRun || isRunning} onClick={() => setDialog("download")} title="This run's results as a CSV, with your edits">Download</Button>
          <Button size="sm" icon={PaperPlaneTiltIcon} disabled={!isRun || isRunning || data?.summary.mode !== "run"} onClick={() => setDialog("send")} title={data?.summary.mode === "run" ? "Send this run's rows to Apollo, Instantly, lemlist, or your own tool" : "Only a full run can be sent"}>Send</Button>
          <span className="split">
            <Button size="sm" variant="primary" icon={<PlayIcon weight="fill" />} disabled={!spec?.columns.length || isRunning} onClick={() => setDialog("full")}>Run all rows</Button>
            <DropdownMenu>
              <DropdownMenu.Trigger render={<Button size="sm" variant="primary" shape="square" aria-label="More ways to run" disabled={!spec?.columns.length || isRunning}><CaretDownIcon weight="bold" /></Button>} />
              <DropdownMenu.Content align="end" className="menu"><MenuItems items={[
                { label: spec ? `Run a sample of ${Math.min(spec.sample_rows, spec.list_rows)} rows` : "Run a sample", icon: FlaskIcon, onClick: () => runSample() },
                { label: "Run all rows", icon: PlayIcon, onClick: () => setDialog("full") },
                { label: failedRows.length ? `Run ${failedRows.length} failed ${failedRows.length === 1 ? "row" : "rows"} again` : "Nothing failed in this run", icon: ArrowClockwiseIcon, disabled: !failedRows.length || !canRerun(failed), onClick: () => rerun(failed, failedRows) },
              ]} /></DropdownMenu.Content>
            </DropdownMenu>
          </span></>}
      </header>

      {where.table && <div className="bar">
        {table && table.runs.length > 0 ? (
          <MenuButton name="Runs" icon={<ClockCounterClockwiseIcon />} width={300} items={<DropdownMenu.Group><DropdownMenu.Label>Every run of this table</DropdownMenu.Label>
            {table.runs.map((r) => <DropdownMenu.Item key={r.id} icon={r.mode === "sample" ? FlaskIcon : PlayIcon} selected={r.id === where.run} onClick={() => go(where.table, r.id)}>
              <span className="runrow"><span>{runName(r)}<small>{runLabel(r.id)}{r.reviewed ? ", reviewed" : ""}{r.status.startsWith("stopped") ? ", stopped early" : ""}</small></span><small>{r.rows.toLocaleString()} {r.rows === 1 ? "row" : "rows"}</small></span></DropdownMenu.Item>)}</DropdownMenu.Group>}>
            <span>{onLive ? "Running now" : current ? `${runName(current)}, ${runLabel(current.id)}` : "Runs"}</span><CaretDownIcon weight="bold" className="caret" />
          </MenuButton>
        ) : <span className="tool still"><ClockCounterClockwiseIcon />{isRunning ? "Running now" : "Not run yet"}</span>}
        <span className="rule" />
        <MenuButton name="Columns" icon={<ColumnsIcon />} on={hidden.length > 0} width={240} items={<DropdownMenu.Group><DropdownMenu.Label>Columns shown</DropdownMenu.Label>
          {allKeys.map((key) => <DropdownMenu.CheckboxItem key={key} checked={!hidden.includes(key)} closeOnClick={false} onCheckedChange={(on) => keepView(on ? hidden.filter((h) => h !== key) : [...hidden, key], pinned)}>{shown ? columnName(shown, key) : key}</DropdownMenu.CheckboxItem>)}</DropdownMenu.Group>}>
          <span className="wide">{hidden.length ? `${allKeys.length - hidden.filter((h) => allKeys.includes(h)).length} of ${allKeys.length}` : allKeys.length} columns</span>
        </MenuButton>
        <span className="tool still wide"><RowsIcon />{onLive ? (live?.total_rows || 0).toLocaleString() : viewRows.length === counts.all ? counts.all.toLocaleString() : `${viewRows.length.toLocaleString()} of ${counts.all.toLocaleString()}`} rows</span>
        {data && !onLive && <>
          <MenuButton name="Filter" icon={<FunnelSimpleIcon />} on={!!filter} width={220} items={perColumn(filterItems)} />
          <MenuButton name="Sort" icon={<ArrowsDownUpIcon />} on={!!sort} width={220} items={perColumn(sortItems)} />
          <label className="tool search"><MagnifyingGlassIcon /><input className="searchbox" value={search} placeholder="Search" aria-label="Search the rows" onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Escape") { setSearch(""); e.currentTarget.blur(); } }} /></label></>}
        <button type="button" className={cx("tool", totals && "on")} aria-pressed={totals} aria-label="Totals" title="Totals for each column" onClick={() => setTotals((v) => !v)}><SigmaIcon /></button>
        <span className="sp" />
        {data?.edit_column && !onLive && <Tabs variant="segmented" size="sm" className="segs" value={seg} onValueChange={(v) => { setSeg(v as typeof seg); if (v === "approve" || v === "reject") setTrouble(null); }} tabs={([["all", "All", counts.all], ["todo", "To review", todo], ["approve", "Approved", counts.approve], ["reject", "Rejected", counts.reject]] as const)
          .map(([value, name, n]) => ({ value, label: <span className="seg">{name}<small>{n.toLocaleString()}</small></span> }))} />}
        <Button size="sm" icon={PlusIcon} disabled={!spec || isRunning} onClick={addColumn}>Add column</Button>
      </div>}

      <Slide>{isRunning && <div className="live" role="status">
        <span className="dot" /><b>{job.by === "agent" ? "An agent is running this table" : job.mode === "run" ? "Running all rows" : "Running a sample"}</b>
        {live?.total_cells ? <>
          {live.column && <span className="dim opt">Column {live.columns.findIndex((c) => c.name === live.column) + 1} of {live.columns.length}: {label(live.column)}{live.total_rows ? `, ${(live.column_done?.[live.column] ?? 0).toLocaleString()} of ${live.total_rows.toLocaleString()} rows` : ""}</span>}
          <span className="gauge"><i style={{ width: `${(live.cells_done / Math.max(1, live.total_cells)) * 100}%` }} /></span>
          <span className="dim roll"><NumberTicker value={live.cells_done} duration={600} /> of {live.total_cells.toLocaleString()} cells</span>
          <span className="dim opt roll"><NumberTicker value={live.cost} format={USD_LIVE} locale="en-US" duration={600} />{live.max_usd ? ` of ${money(live.max_usd, 2)} cap` : ""}</span>
          {Object.entries(live.credits || {}).slice(0, 2).map(([p, n]) => <span key={p} className="dim opt">{n.toLocaleString()}{live.credit_limits?.[p] != null ? ` of ${live.credit_limits[p].toLocaleString()}` : ""} {live.credit_names?.[p] || label(p)} credits</span>)}
          {onLive && (live.total_rows || 0) > live.rows.length && <span className="dim opt">Showing the first {live.rows.length.toLocaleString()} rows</span>}
        </> : <span className="dim">Starting</span>}
        <span className="sp" />
        {job.by === "agent" && isRun && <Button size="sm" className="dark" onClick={() => setWatching(!watching)}>{watching ? "Back to the last run" : "Watch it"}</Button>}
        <Button size="sm" className="dark" icon={<StopIcon weight="fill" />} disabled={stopping} onClick={stop} title="Finishes the cells in progress and keeps everything done so far">{stopping ? "Stopping" : "Stop"}</Button>
      </div>}</Slide>
      {!isRunning && newRun && <div className="banner new"><CheckCircleIcon weight="fill" /><span><b>A new run is ready.</b> {runName(newRun)}, {newRun.rows.toLocaleString()} rows, {runLabel(newRun.id)}</span><Button size="sm" variant="primary" onClick={() => go(where.table, newRun.id)}>Show it</Button><IconButton icon={XIcon} label="Not now" onClick={() => { knownRuns.current.add(newRun.id); setFresh(null); }} /></div>}
      {job?.state === "failed" && <div className="banner bad"><WarningCircleIcon weight="fill" /><span><b>The {job.mode === "run" ? "full run" : "sample"} stopped.</b> {(job.problems || []).join("; ")}</span><IconButton icon={XIcon} label="Dismiss" onClick={() => setJob(null)} /></div>}
      {!isRunning && !newRun && isRun && data.summary.status.startsWith("stopped") && (
        <div className="banner"><StopIcon weight="fill" /><span><b>{data.summary.status === "stopped" ? "This run was stopped early." : `This run stopped at its ${stopText(data.summary)}.`}</b> The finished cells are remembered, so running it again does not pay for them twice.</span>
          <Button size="sm" onClick={() => (data.summary.mode === "run" ? setDialog("full") : runSample())}>Run it again</Button></div>)}
      {!isRunning && !newRun && data && !data.summary.status.startsWith("stopped") && spec && data.summary.spec_hash && spec.spec_hash !== data.summary.spec_hash && (
        <div className="banner"><WarningCircleIcon /><span>The columns have changed since this run, so the table shows the old results.</span><Button size="sm" onClick={() => runSample()}>Run a sample</Button></div>)}
      {!isRunning && data?.summary.mode === "list" && spec && (
        <div className="banner"><TableIcon /><span>{spec.columns.length ? "This table has not run yet." : `A new table with ${spec.list_rows.toLocaleString()} ${spec.list_rows === 1 ? "row" : "rows"} from ${spec.list}. Add its first column, or ask your agent to.`}</span>
          {spec.columns.length ? <Button size="sm" variant="primary" onClick={() => runSample()}>Run a sample</Button> : <Button size="sm" variant="primary" icon={PlusIcon} onClick={addColumn}>Add a column</Button>}</div>)}
      {bar && data && <div className="chips">
        {filter && <Chip clear={() => setFilter(null)} title="Show all rows"><FunnelSimpleIcon />{columnName(data, filter.key)} {filter.result ? RESULT_WORDS[filter.result] : `is ${(filter.value || "empty").slice(0, 28)}`}</Chip>}
        {sort && <Chip clear={() => setSort(null)} title="Clear the sort"><ArrowsDownUpIcon />{columnName(data, sort.key)}, {sort.by === "cost" ? "highest cost first" : sort.dir === 1 ? "A to Z" : "Z to A"}</Chip>}
        {trouble && <Chip clear={() => setTrouble(null)} title="Show all rows">{trouble === "failed" ? <><WarningCircleIcon />Rows where a step failed</> : <><EraserIcon />Rows where a check blanked the text</>}</Chip>}
        {words.length > 0 && <Chip clear={() => setSearch("")} title="Clear the search"><MagnifyingGlassIcon />{viewRows.length.toLocaleString()} {viewRows.length === 1 ? "row has" : "rows have"} “{search.trim()}”</Chip>}
        {rowOrder.length > 0 && !sort && <Chip clear={() => keepRowOrder([])} title="Back to the run's order"><RowsIcon />In your own order</Chip>}
        {spec && spec.dedupe.length > 0 && <Chip clear={() => dedupeBy([])} title="Keep duplicate rows"><RowsIcon />{spec.duplicates.toLocaleString()} {spec.duplicates === 1 ? "duplicate" : "duplicates"} left out by {spec.dedupe.map(label).join(" and ")}</Chip>}
        {range && rangeCount > 1 && <span className="chip pick"><b>{rangeCount.toLocaleString()} cells</b> {rangeWhere()}
          <button type="button" className="word" onClick={copyRange}>Copy</button>{canRerun(range.cols) && <button type="button" className="word" onClick={() => rerun(range.cols, range.rows)}>Run again</button>}
          {data.edit_column && <><button type="button" className="word" onClick={() => decideMany(range.rows, "approve")}>Approve<kbd aria-hidden="true">A</kbd></button><button type="button" className="word" onClick={() => decideMany(range.rows, "reject")}>Reject<kbd aria-hidden="true">R</kbd></button>{anyDecided(range.rows) && <button type="button" className="word" title="Take approve or reject off these rows" onClick={() => decideMany(range.rows, "")}>Clear<kbd aria-hidden="true">C</kbd></button>}</>}
          <button type="button" onClick={() => setRange(null)} aria-label="Let go of the selection"><XIcon weight="bold" /></button></span>}
      </div>}

      <main className="main">
        <div className="gridwrap">
          {error && <div className="empty"><p><b>This table could not be read.</b><br />{error}</p></div>}
          {!error && (shown ? <Grid data={shown} live={onLive} rows={onLive ? liveData!.rows : viewRows} totals={totals} selected={selected} open={panelOpen} column={tab === "col" && panelOpen ? column : null}
            hidden={hidden} pinned={pinned} sort={sort} order={order} range={onLive ? null : range} onRange={setRange} onHold={setHeld} fieldsOpen={fieldsOpen} onToggleFields={toggleFields}
            editable={spec && !isRunning ? spec.columns.map((c) => c.name) : []} onEditColumn={editCol} onAdd={addColumn} onMoveColumn={moveColumn} onMoveRow={moveRow}
            onSelect={(row, col, open) => {
              setSelected({ row, col });
              // The column panel follows the selected cell, unless a column is being edited there.
              if (!editing) setColumn(col);
              // What is being written in a column's settings is never lost to a stray click.
              if (open && !editing) { setTab("cell"); setPanelOpen(true); }
            }} onHeaderMenu={headerMenu} onCellMenu={cellMenu} api={grid} onSpace={toggleDetails}
            onCopyCell={(row, key) => { if (shown) { copy(keyOf(shown, row, key)); flash("Copied"); } }} />
            : noTables ? <Start folder={workspace!.folder} into={where.folder} onUpload={() => setDialog("new")} /> : <div className="empty"><p>Reading the table</p></div>)}
          {shown && !onLive && !viewRows.length && counts.all > 0 && <div className="nothing">No rows match. <button type="button" onClick={() => { setFilter(null); setSeg("all"); setTrouble(null); setSearch(""); }}>Show all rows</button></div>}
        </div>
        {panelOpen && <aside className="panel" aria-label="Details" onClick={(e) => {
          // After a click on one of its buttons the keys are the table's again, or Space would press that button once more.
          const now = document.activeElement;
          if (e.detail && !editing && now instanceof HTMLButtonElement && e.currentTarget.contains(now)) grid.current.focus();
        }}>{panel()}</aside>}
      </main>

      <footer className="foot">
        <nav className="tabs" aria-label="Tables">{tablesHere.map((t) => (
          <button type="button" key={t.name} className={t.name === where.table ? "on" : ""} aria-current={t.name === where.table ? "page" : undefined} onClick={() => go(t.name)} title={t.spec}
            onContextMenu={(e) => { e.preventDefault(); setMenu({ x: e.clientX, y: e.clientY - 80, title: t.name, items: [
              { label: "Open", icon: TableIcon, onClick: () => go(t.name) }, { label: "Move to another folder", icon: FolderIcon, onClick: () => setMoving(t.name) }] }); }}>
            {running.includes(t.name) ? <span className="dot" title="Running now" /> : <TableIcon />}{t.name}</button>))}
          <button type="button" onClick={() => setDialog("new")}><PlusIcon weight="bold" />New table</button></nav>
        <span className="sp" />
        {!onLive && ([["failed", counts.failed, <WarningCircleIcon weight="fill" />, "Rows where a step failed, such as a website that would not load. Run them again from the menu beside Run all rows, or approve or reject them to take them off this count."],
          ["blanked", counts.blanked, <EraserIcon weight="fill" />, "Rows where a check left a cell empty, because the text broke one of your rules. Approve or reject them to take them off this count."]] as const).map(([kind, n, icon, why]) => n > 0 && (
          <button type="button" key={kind} className={cx("look", trouble === kind && "on")} aria-pressed={trouble === kind} title={why}
            onClick={() => { setSeg("all"); setTrouble(trouble === kind ? null : kind); }}>{icon}{n.toLocaleString()} {kind}</button>))}
        <span className="here"><LaptopIcon />On this computer only</span>
        {updates && <button type="button" className={cx("version", updates.newer && "new")} onClick={() => setUpdatesOpen(true)} title="Updates">{updates.newer ? "New version" : versionWords(updates.version)}</button>}
      </footer>
      {menu && <PointMenu key={`${menu.x}:${menu.y}`} menu={menu} close={closeMenu} />}
      {updates?.welcome && !dialog && !updatesOpen && <WelcomeDialog onClose={() => { setUpdates({ ...updates, welcome: false }); setWelcomed().catch(() => { /* it is shown once more next time */ }); }} />}
      {updatesOpen && updates && <UpdatesDialog updates={updates} onChange={setUpdates} onClose={() => setUpdatesOpen(false)} />}
      {question && <Ask question={question} done={() => setQuestion(null)} />}
      {dialog === "new" && workspace && <NewTableDialog root={workspace.folder} folder={where.folder} onClose={() => setDialog(null)} onMade={async (name) => {
        setDialog(null);
        setWorkspace(await getWorkspace());
        location.hash = `table=${encodeURIComponent(name)}&run=`;
      }} />}
      {dialog === "full" && spec && <FullRunDialog table={spec.table} columns={spec.columns} onClose={() => setDialog(null)} onSample={runSample}
        onStarted={(started) => { setDialog(null); setJob(started); }} />}
      {dialog === "download" && data && <DownloadDialog data={data} onClose={() => setDialog(null)} />}
      {dialog === "send" && data && <SendDialog table={data.table} run={data.run} onClose={() => setDialog(null)} />}
      {dialog === "folder" && <NewFolderDialog onClose={() => setDialog(null)}
        onMade={async (folder) => { setDialog(null); setWorkspace(await getWorkspace()); openFolder(folder); }} />}
      {moving && workspace && <MoveDialog table={moving} current={workspace.tables.find((t) => t.name === moving)?.folder ?? ""}
        folders={workspace.folders} onClose={() => setMoving(null)}
        onMoved={async () => { const name = moving; setMoving(null); setWorkspace(await getWorkspace()); location.hash = `table=${encodeURIComponent(name)}&run=`; }} />}
    </div>
    </TooltipProvider></Toasty>
  );
}
