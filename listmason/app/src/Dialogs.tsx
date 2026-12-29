// The app's windows: a new table, folders, the full run, the download, and sending.

import { Fragment, useEffect, useMemo, useState } from "react";
import { CopyIcon, GithubLogoIcon, LinkedinLogoIcon, StarIcon, TerminalWindowIcon, UploadSimpleIcon, XLogoIcon } from "@phosphor-icons/react";
import { type Credits, createFolder, createTable, downloadUrl, getFull, moveTable, sendPlan, sendRows, startFull, switchUpdates, type FolderInfo, type SendBody, type SendPlan, type FullPlan, type Job, type RunData, type SpecData, type Updates } from "./api";
import { isJudge, label, runLabel } from "./lib";
import { Button, cx, Dialog, Lbl, Logo, Pick, say, TextBox, Tick, Toggle } from "./ui";

const usd = (x: number | null | undefined) => `$${Number(x || 0).toFixed(Number(x || 0) < 0.1 && Number(x || 0) > 0 ? 4 : 2)}`;
const Foot = ({ children }: { children: React.ReactNode }) => <div className="dfoot">{children}</div>;
const Wrong = ({ children }: { children: React.ReactNode }) => <div className="callout bad">{children}</div>;

// ---------------------------------------------------------------------------
// Starting: ask an agent, or upload a list
// ---------------------------------------------------------------------------

function Prompt({ children: prompt }: { children: string }) {
  const copy = async () => { try { await navigator.clipboard.writeText(prompt); say("Copied"); } catch { say("Could not copy. Select the text instead", true); } };
  return <div className="agentprompt"><p>{prompt}</p><Button size="sm" icon={CopyIcon} onClick={copy}>Copy</Button></div>;
}

function AgentPrompt({ folder, into }: { folder: string; into: string }) {
  return <Prompt>{`Make a new ListMason table from my list, inside ${folder}${into ? `/${into}` : ""}. Read ListMason's AGENTS.md first, add the columns the job needs, run a sample, and tell me when it is ready to review.`}</Prompt>;
}

// ---------------------------------------------------------------------------
// The first time ListMason is opened on a computer
// ---------------------------------------------------------------------------

export function WelcomeDialog({ onClose }: { onClose: () => void }) {
  const link = (href: string, children: React.ReactNode, className = "golink") => <a className={className} href={href} target="_blank" rel="noopener noreferrer">{children}</a>;
  return (
    <Dialog title="Thanks for being an early tester" onClose={onClose}>
      <p>You are one of the first people to run ListMason. If you like it, please give it a star on GitHub. It helps other people find it.</p>
      {link("https://github.com/creatop-gtm/listmason", <><GithubLogoIcon weight="fill" />Star ListMason on GitHub<StarIcon weight="fill" className="star" /></>, "golink main")}
      <Lbl>Follow to stay up to date</Lbl>
      <div className="golinks">
        {link("https://www.linkedin.com/in/jimmyresetar/", <><LinkedinLogoIcon weight="fill" />LinkedIn</>)}
        {link("https://x.com/jimmyresetar", <><XLogoIcon weight="bold" />X</>)}
      </div>
      <Foot><Button size="sm" autoFocus onClick={onClose}>Start using ListMason</Button></Foot>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Which version this is, and whether a newer one is out
// ---------------------------------------------------------------------------

/** "0.1.0a1" and "0.1.0-alpha.1", the way a person says it. */
export const versionWords = (v: string) => v.replace(/[-.]?(alpha|beta|rc|a|b)[-.]?(\d+)?$/, (_, stage: string, n = "") => ` ${{ a: "alpha", b: "beta" }[stage] ?? stage} ${n}`.trimEnd());

export function UpdatesDialog({ updates, onChange, onClose }: { updates: Updates; onChange: (u: Updates) => void; onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  const flip = async (on: boolean) => {
    setBusy(true);
    try { onChange(await switchUpdates(on)); } catch (e) { say(String((e as Error).message || e), true); }
    setBusy(false);
  };
  return (
    <Dialog title={updates.newer ? `Version ${versionWords(updates.newer)} is out` : "Updates"} onClose={onClose}>
      <p>You have version {versionWords(updates.version)}.{updates.on && !updates.newer && !busy && !updates.failed ? " It is the newest one." : ""}</p>
      {updates.newer && <>
        <p>Paste this into your agent to update. Your tables and keys stay as they are.</p>
        <Prompt>Update ListMason to the newest version: follow "Updating" in its SETUP.md, then tell me what changed.</Prompt></>}
      {updates.failed && <p className="hint">GitHub could not be reached just now. It is tried again in an hour.</p>}
      <div className="switchline"><Toggle on={updates.on} onChange={(on) => { if (!busy) flip(on); }} label="Tell me about new versions" />
        <div><b>Tell me about new versions</b><p className="hint">Once a day, this asks GitHub for the newest version. Nothing about you or your tables goes with it.</p></div></div>
      <Foot>{updates.newer && <a href={updates.url} target="_blank" rel="noopener noreferrer">What changed</a>}<Button size="sm" onClick={onClose}>Close</Button></Foot>
    </Dialog>
  );
}

export function Start({ folder, into, onUpload }: { folder: string; into: string; onUpload: () => void }) {
  return (
    <div className="start">
      <h1>Start a new table</h1>
      <p>Your agent can build it for you, or you can set it up here.</p>
      <div className="card"><div className="cardhead"><span className="tile review"><TerminalWindowIcon weight="duotone" /></span><div><b>Ask your agent</b><p>Paste this into Claude Code or Codex. The table opens here when it is ready.</p></div></div>
        <AgentPrompt folder={folder} into={into} /></div>
      <button type="button" className="card" onClick={onUpload}><div className="cardhead"><span className="tile read"><UploadSimpleIcon weight="duotone" /></span><div><b>Upload a CSV</b><p>Any list with a header row. It stays on this computer.</p></div></div></button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// + New table
// ---------------------------------------------------------------------------

/** The header row of a CSV, read the way a spreadsheet would: quotes may hold commas. Split
 *  by commas, semicolons, or tabs, whichever gives the most columns, as the server does. */
const headersOf = (text: string): string[] => [",", ";", "\t"].map((mark) => splitHeader(text, mark)).reduce((a, b) => (b.length > a.length ? b : a));

function splitHeader(text: string, mark: string): string[] {
  const line = text.replace(/^﻿/, "").split(/\r?\n/)[0] || "";
  const out: string[] = [];
  let cur = "", quoted = false;
  for (let i = 0; i < line.length; i++) {
    const c = line[i];
    if (quoted) {
      if (c === '"' && line[i + 1] === '"') { cur += '"'; i++; }
      else if (c === '"') quoted = false;
      else cur += c;
    } else if (c === '"') quoted = true;
    else if (c === mark) { out.push(cur.trim()); cur = ""; }
    else cur += c;
  }
  out.push(cur.trim());
  return out.filter(Boolean);
}

export function NewTableDialog({ root, folder, onClose, onMade }: { root: string; folder: string; onClose: () => void; onMade: (table: string) => void }) {
  const [file, setFile] = useState<{ name: string; text: string } | null>(null);
  const [over, setOver] = useState(false);
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const headers = useMemo(() => (file ? headersOf(file.text) : []), [file]);
  const lines = useMemo(() => (file ? file.text.split(/\r?\n/).filter((l) => l.trim()).length - 1 : 0), [file]);

  const pick = async (f: File | undefined) => {
    setError("");
    if (!f) return;
    if (f.size > 50 * 1024 * 1024) { setError("That file is over 50 MB. Split the list first."); return; }
    // Read strictly: a file in another encoding would come in with its accented letters broken.
    let text = "";
    try { text = new TextDecoder("utf-8", { fatal: true }).decode(await f.arrayBuffer()); } catch {
      setFile(null);
      setError(`${f.name} is not saved as UTF-8, so letters like é or č would break. In Excel, save it again as “CSV UTF-8”.`);
      return;
    }
    const rows = text.split(/\r?\n/).filter((l) => l.trim()).length - 1;
    if (text.includes("\0") || rows < 1) {
      setFile(null);
      setError(text.includes("\0") ? `${f.name} is not a text file. Export your list as a CSV.` : rows < 0 ? `${f.name} is empty.` : `${f.name} has a header but no rows.`);
      return;
    }
    setFile({ name: f.name, text });
    if (!name) setName(f.name.replace(/\.csv$/i, ""));
  };

  const make = async () => {
    if (!file) return;
    setBusy(true);
    setError("");
    try {
      const made = await createTable(name, file.name, file.text, folder);
      onMade(made.table);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  return (
    <Dialog title="New table" onClose={onClose}>
      <Lbl>Your list</Lbl>
      <label className={cx("drop", over && "over")} onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); pick(e.dataTransfer.files?.[0]); }}>
        <input type="file" accept=".csv,text/csv" onChange={(e) => pick(e.target.files?.[0])} />
        <UploadSimpleIcon weight="duotone" />
        {file ? <span><b>{file.name}</b>About {lines.toLocaleString()} {lines === 1 ? "row" : "rows"}, {headers.length} {headers.length === 1 ? "column" : "columns"}: {headers.slice(0, 5).join(", ")}{headers.length > 5 ? ", and more" : ""}</span>
          : <span><b>Choose a CSV, or drop it here</b>Any list with a header row</span>}
      </label>
      <Lbl>Name</Lbl>
      <TextBox label="Name" value={name} onChange={setName} placeholder="For example, plastics makers" onEnter={() => { if (file && name.trim()) make(); }} />
      <p className="hint">Saved in {folder ? <b>{folder}</b> : "the top folder"}. The full run waits until you have looked at a sample.</p>
      {error && <Wrong>{error}</Wrong>}
      <div className="or"><span>or ask your agent</span></div>
      <AgentPrompt folder={root} into={folder} />
      <Foot><Button size="sm" onClick={onClose}>Cancel</Button><Button size="sm" variant="primary" disabled={!file || !name.trim() || busy} loading={busy} onClick={make}>Make the table</Button></Foot>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Folders
// ---------------------------------------------------------------------------

export const folderLabel = (name: string) => name || "Not in a folder";

export function NewFolderDialog({ onClose, onMade }: { onClose: () => void; onMade: (folder: string) => void }) {
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const make = async () => {
    setBusy(true);
    setError("");
    try {
      onMade((await createFolder(name)).folder);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };
  return (
    <Dialog title="New folder" onClose={onClose}>
      <TextBox autoFocus label="Folder name" value={name} onChange={setName} placeholder="For example, spring campaigns" onEnter={() => { if (name.trim()) make(); }} />
      <p className="hint">It is a real folder on your computer, so an agent can file tables the same way.</p>
      {error && <Wrong>{error}</Wrong>}
      <Foot><Button size="sm" onClick={onClose}>Cancel</Button><Button size="sm" variant="primary" disabled={!name.trim()} loading={busy} onClick={make}>Make folder</Button></Foot>
    </Dialog>
  );
}

export function MoveDialog({ table, current, folders, onClose, onMoved }: {
  table: string; current: string; folders: FolderInfo[]; onClose: () => void; onMoved: (folder: string) => void;
}) {
  const options = folders.filter((f) => f.name && f.name !== current);
  const [to, setTo] = useState(options[0]?.name || "");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const move = async () => {
    setBusy(true);
    setError("");
    try {
      onMoved((await moveTable(table, to)).folder);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };
  return (
    <Dialog title={`Move ${table}`} onClose={onClose}>
      {options.length ? <>
        <Lbl>To the folder</Lbl>
        <Pick label="Folder" value={to} onChange={setTo} options={options.map((f) => ({ value: f.name, label: f.name }))} />
        <p className="hint">The list and every run move with it, and your go on a sample still counts.</p>
      </> : <p className="hint">There is no other folder yet. Make one from the folder menu at the top left.</p>}
      {error && <Wrong>{error}</Wrong>}
      <Foot><Button size="sm" onClick={onClose}>Cancel</Button><Button size="sm" variant="primary" disabled={!to} loading={busy} onClick={move}>Move</Button></Foot>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Run all rows
// ---------------------------------------------------------------------------

/** What a run is expected to take and where it stops: dollars first, then each provider's credits on their own. */
function Limits({ plan, columns, cap, setCap, limits, setLimits }: {
  plan: FullPlan; columns: SpecData["columns"]; cap: string; setCap: (v: string) => void; limits: Record<string, string>; setLimits: (v: Record<string, string>) => void;
}) {
  const split = plan.split || [];  // missing while an older ListMason still answers, right after an update
  const credits = plan.credits || [];
  const onlyAi = split.every((c) => columns.find((x) => x.name === c.name)?.type === "ai");
  const head = (name: string) => <><b>{name}</b><small>Expected</small><small>Stop at</small></>;
  return (
    <div className="limits">
      {head("Money")}
      <span>{onlyAi ? "AI models" : "AI models and other paid calls"}
        {split.length === 1 ? <small>{label(split[0].name)}</small> : split.map((c) => <small key={c.name}>{label(c.name)}, {usd(c.usd)}</small>)}</span>
      <b>{usd(plan.projected_usd)}</b>
      <span className="capline">$<TextBox label="Stop the run at this cost, in dollars" className="cap" value={cap} onChange={setCap} inputMode="decimal" /></span>
      {credits.length > 0 && <><hr />{head("Credits")}</>}
      {credits.map((c) => <Fragment key={c.provider}>
        <span>{c.name}{c.columns.map((x) => <small key={x.name}>{label(x.name)}, up to {x.each.toLocaleString()} a row</small>)}</span>
        <b>{c.expected ? "about " : ""}{c.expected.toLocaleString()}</b>
        <TextBox label={`Stop the run at this many ${c.name} credits`} className="cap" value={limits[c.provider] ?? ""} onChange={(v) => setLimits({ ...limits, [c.provider]: v })} inputMode="decimal" />
      </Fragment>)}
    </div>
  );
}

/** "5,760" as 5760, and NaN for anything that is not a number of credits. */
const readCredits = (text: string) => (/^\d[\d,]*(\.\d+)?$/.test(text.trim()) ? Number(text.replace(/,/g, "")) : NaN);

export function FullRunDialog({ table, columns, onClose, onStarted, onSample }: {
  table: string; columns: SpecData["columns"]; onClose: () => void; onStarted: (job: Job) => void; onSample: () => void;
}) {
  const [plan, setPlan] = useState<FullPlan | null>(null);
  const [error, setError] = useState("");
  const [go, setGo] = useState(false);
  const [cap, setCap] = useState("");
  const [limits, setLimits] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    getFull(table).then((p) => {
      setPlan(p);
      setLimits(Object.fromEntries((p.credits || []).map((c) => [c.provider, (c.low ? c.default : c.limit).toLocaleString("en-US")])));
      if (p.max_usd != null) {
        const needed = p.projected_usd != null && p.projected_usd > p.max_usd ? Math.ceil(p.projected_usd * 1.2 * 100) / 100 : p.max_usd;
        setCap(needed.toFixed(2));
      }
    }).catch((e) => setError((e as Error).message));
  }, [table]);

  if (!plan) return <Dialog title="Run all rows" onClose={onClose}>{error ? <Wrong>{error}</Wrong> : <p className="hint">Reading the table</p>}</Dialog>;

  const projected = plan.projected_usd ?? 0;
  const capNumber = Number(cap);
  const capOk = cap.trim() !== "" && Number.isFinite(capNumber) && capNumber >= projected;
  const short = (plan.credits || []).filter((c) => !(readCredits(limits[c.provider] ?? "") >= c.expected));
  const needsGo = plan.review_required && plan.verdict !== "go";
  const over = plan.max_usd != null && projected > plan.max_usd;

  const run = async () => {
    setBusy(true);
    setError("");
    try {
      const body: { go?: boolean; max_usd?: number; credits?: Credits } = {};
      if (plan.credits?.length) body.credits = Object.fromEntries(plan.credits.map((c) => [c.provider, readCredits(limits[c.provider])]));
      if (needsGo) body.go = go;
      if (plan.max_usd == null || Math.abs(capNumber - plan.max_usd) > 0.001) body.max_usd = capNumber;
      const { job } = await startFull(table, body);
      onStarted(job);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  return (
    <Dialog title={plan.rows ? `Run all ${plan.rows.toLocaleString()} rows` : "Run all rows"} onClose={onClose}>
      {!plan.ready ? <>
        <p>{plan.reason.charAt(0).toUpperCase() + plan.reason.slice(1)}{/[.!?]$/.test(plan.reason) ? "" : "."}</p>
        <Foot><Button size="sm" onClick={onClose}>Close</Button>
          {plan.reason.includes("sample") && !plan.reason.includes("no columns") && <Button size="sm" variant="primary" onClick={() => { onClose(); onSample(); }}>Run a sample</Button>}</Foot>
      </> : <>
        <p>Every row of <b>{plan.list}</b> goes through every column. Rows the sample already did are remembered and cost nothing.</p>
        <p className="hint">Worked out from your sample of {plan.sample!.rows} rows, {runLabel(plan.sample!.run)}.{plan.sample!.approved || plan.sample!.rejected ? ` You approved ${plan.sample!.approved} and rejected ${plan.sample!.rejected}.` : ""}</p>
        <Limits plan={plan} columns={columns} cap={cap} setCap={setCap} limits={limits} setLimits={setLimits} />
        <p className="hint">The run stops {plan.credits?.length ? "at whichever limit it reaches first" : "at this limit"}. Finished cells are kept.</p>
        {short.map((c) => <p key={c.provider} className="hint bad">The {c.name} limit has to be at least the expected {c.expected.toLocaleString()}, or the run would refuse to start.</p>)}
        {!capOk && <p className="hint bad">This has to be at least the expected {usd(projected)}, or the run would refuse to start.</p>}
        {capOk && plan.max_usd != null && Math.abs(capNumber - plan.max_usd) > 0.001 && <p className="hint">The table's cap changes from {usd(plan.max_usd)} to ${capNumber.toFixed(2)}{over ? ", since it was below the expected cost" : ""}.</p>}
        {plan.review_required && (plan.verdict === "go" ? <p className="hint">Your go on this sample is already recorded.</p>
          : <Tick checked={go} onChange={setGo}>I have looked at the sample, and the whole list may run</Tick>)}
        {error && <Wrong>{error}</Wrong>}
        <Foot><Button size="sm" onClick={onClose}>Cancel</Button>
          <Button size="sm" variant="primary" disabled={!capOk || short.length > 0 || (needsGo && !go)} loading={busy} onClick={run}>Run {plan.rows?.toLocaleString()} rows</Button></Foot>
      </>}
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Download CSV
// ---------------------------------------------------------------------------

/** Columns worth sending: the list and what the run wrote, without the working
 *  columns (a draft a check replaced, a check's flags and notes, a judge, an email check's details). */
function defaultColumns(data: RunData): string[] {
  // A draft a check column read is replaced by the check's own text.
  const drafts = data.steps.filter((s) => s.type === "check" && typeof s.config.text === "string")
    .map((s) => (s.config.text as string).match(/^\s*\{\{\s*([\w ]+?)\s*\}\}\s*$/)?.[1]).filter(Boolean);
  const out = data.outputs.filter((o) => {
    if (drafts.includes(o)) return false;
    const step = data.steps.find((s) => o === s.name || o.startsWith(`${s.name}_`));
    if (!step) return true;
    if (isJudge(step)) return false;
    if ((step.type === "check" || step.type === "verify") && o !== step.name) return false;
    return true;
  });
  return [...data.inputs, ...out];
}

export function DownloadDialog({ data, onClose }: { data: RunData; onClose: () => void }) {
  const all = useMemo(() => [...data.inputs, ...data.outputs], [data]);
  const [chosen, setChosen] = useState<string[]>(() => defaultColumns(data));
  const [skipRejected, setSkipRejected] = useState(true);
  const [filled, setFilled] = useState(data.edit_column || "");
  const hasReview = !!data.edit_column && data.rows.some((r) => r.decision);

  const count = useMemo(() => data.rows.filter((r) => {
    if (data.edit_column && r.decision === "reject" && skipRejected) return false;
    if (!filled) return true;
    let value = r.inputs[filled] || "";
    if (filled === data.edit_column) value = r.edited ?? (r.decision === "reject" ? "" : value);
    return value.trim() !== "";
  }).length, [data, skipRejected, filled]);

  // What a sending tool's import will make of the file: it needs an email column, and
  // turns the rest into variables, whose merge tags cannot hold spaces or punctuation.
  const notes = useMemo(() => {
    const out: string[] = [];
    const lower = chosen.map((c) => c.toLowerCase());
    if (!lower.some((c) => c === "email" || c.endsWith("email") || c.startsWith("email_address"))) out.push("No email column is chosen. A sending tool needs one to import people.");
    const odd = chosen.filter((c) => /[^A-Za-z0-9_]/.test(c));
    if (odd.length) out.push(`These headers have spaces or punctuation, which merge tags cannot hold: ${odd.join(", ")}. Rename them on import, or in the table.`);
    const text = (r: RunData["rows"][number], c: string) => (c === data.edit_column && r.edited) || r.inputs[c] || r.cells[c]?.value || "";
    const breaks = chosen.filter((c) => data.rows.some((r) => text(r, c).includes("\n")));
    if (breaks.length) out.push(`There are line breaks in ${breaks.join(", ")}. Read one in a test email first.`);
    if (!lower.includes("first_name")) out.push("There is no first_name column, so a first name in the copy would be empty.");
    return out;
  }, [chosen, data]);

  const toggle = (c: string) => setChosen((now) => now.includes(c) ? now.filter((x) => x !== c) : all.filter((x) => x === c || now.includes(x)));
  const download = () => {
    const a = document.createElement("a");
    a.href = downloadUrl(data.table, data.run, chosen, filled, skipRejected);
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
    onClose();
  };

  return (
    <Dialog title="Download as CSV" onClose={onClose}>
      <p>{data.summary.mode === "sample" ? `This run is a sample of ${data.rows.length} rows. ` : ""}The file is the table as you left it, with your own text in place of the run's.</p>
      <Lbl>Rows</Lbl>
      {data.edit_column && <Tick checked={skipRejected} onChange={setSkipRejected}>Leave out rows you rejected{hasReview ? "" : " (none yet)"}</Tick>}
      <div className="tickline"><Tick checked={!!filled} onChange={(on) => setFilled(on ? data.edit_column || data.outputs[0] || "" : "")}>Only rows with something in</Tick>
        <Pick label="Column that must be filled" value={filled} disabled={!filled} onChange={setFilled} options={all.map((c) => ({ value: c, label: label(c) }))} /></div>
      <Lbl aside={<span className="links"><button type="button" onClick={() => setChosen(defaultColumns(data))}>Suggested</button><button type="button" onClick={() => setChosen(all)}>All</button><button type="button" onClick={() => setChosen([])}>None</button></span>}>Columns, {chosen.length} of {all.length}</Lbl>
      <div className="cols">{all.map((c) => <Tick key={c} checked={chosen.includes(c)} onChange={() => toggle(c)}>{c}</Tick>)}</div>
      {notes.length > 0 && <div className="callout warn">{notes.map((n) => <p key={n}>{n}</p>)}</div>}
      <Foot><Button size="sm" onClick={onClose}>Cancel</Button><Button size="sm" variant="primary" disabled={!chosen.length || !count} onClick={download}>Download {count.toLocaleString()} rows</Button></Foot>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Send to campaign: a sequence or campaign in any sending tool (a plug-in in listmason/senders/)
// ---------------------------------------------------------------------------

const CORE_FIELDS = new Set(["email", "first_name", "last_name", "company", "company_name", "title", "job_title", "website", "phone"]);

export function SendDialog({ table, run, onClose }: { table: string; run: string; onClose: () => void }) {
  const [body, setBody] = useState<SendBody>({ run });
  const [plan, setPlan] = useState<SendPlan | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<Awaited<ReturnType<typeof sendRows>> | null>(null);

  // Every change is read back from the sending platform before the button lights up.
  useEffect(() => {
    let stale = false;
    const timer = setTimeout(() => {
      sendPlan(table, body).then((p) => { if (!stale) { setPlan(p); setError(""); } })
        .catch((e) => { if (!stale) setError((e as Error).message); });
    }, 350);
    return () => { stale = true; clearTimeout(timer); };
  }, [table, body]);

  const change = (patch: SendBody) => setBody((b) => ({ ...b, ...patch }));
  const whereKey = plan ? Object.keys(plan.where)[0] : undefined;
  const allowed = whereKey && plan ? plan.where[whereKey] : [];
  const status = plan?.target?.campaign.status_name;
  const tool = plan?.tool;
  const campaignWord = tool?.campaign || "campaign";
  const contactWord = tool?.contact || "lead";

  const go = async () => {
    if (!plan) return;
    setBusy(true);
    setError("");
    try {
      setDone(await sendRows(table, { ...body, to: plan.to, campaign: plan.campaign, variables: plan.variables, map: plan.map, where: plan.where }));
    } catch (e) {
      setError((e as Error).message);
    }
    setBusy(false);
  };

  if (done) {
    return (
      <Dialog title={`Sent to ${plan?.platform_name ?? "the campaign"}`} onClose={onClose}>
        <p><b>{done.added.toLocaleString()}</b> added to {plan?.target?.campaign.name}.</p>
        <p className="hint">{done.summary}. Recorded with the run.</p>
        <Foot><Button size="sm" variant="primary" onClick={onClose}>Done</Button></Foot>
      </Dialog>
    );
  }

  return (
    <Dialog title="Send to a campaign" onClose={onClose}>
      {!plan ? <p className="hint">{error || "Reading the run"}</p> : !Object.keys(plan.profiles).length ? <>
        <p>No sending account is set up yet.</p>
        <p className="hint">Accounts are named once, in a file called <code>_send.toml</code> in your tables folder, so rows never land in the wrong one. Ask your agent to set yours up for Apollo, Instantly, lemlist, or your own tool: <code>SETUP.md</code> has the steps.</p>
      </> : <>
        <Lbl>Send to</Lbl>
        <Pick label="Account" value={plan.to} placeholder="Choose an account" onChange={(to) => change({ to, campaign: undefined, variables: undefined })}
          options={Object.entries(plan.profiles).map(([k, name]) => ({ value: k, label: name, icon: <Logo name={k.split(".")[0]} /> }))} />
        <Lbl>{campaignWord.charAt(0).toUpperCase() + campaignWord.slice(1)}</Lbl>
        <TextBox label={`${campaignWord} id`} value={body.campaign ?? plan.campaign} placeholder={tool?.campaign_hint || `the ${campaignWord}'s id`} onChange={(v) => change({ campaign: v.trim() })} />
        {plan.target && <p className="hint">{plan.target.workspace.name}, <b>{plan.target.campaign.name}</b>, {status}</p>}
        {status === "active" && <div className="callout warn"><b>This {campaignWord} is active</b>The {contactWord}s start getting messages on its schedule.</div>}
        {tool && !tool.tested && <div className="callout warn"><b>{tool.label} has not been tested live yet</b>Send a few rows first and check them there.</div>}
        {whereKey && <><Lbl>Addresses the email check called</Lbl>
          <div className="tickrow">{["safe", "risky", "unknown"].map((v) => <Tick key={v} checked={allowed.includes(v)} onChange={(on) => change({ where: { [whereKey]: on ? [...allowed, v] : allowed.filter((x) => x !== v) } })}>{label(v)}</Tick>)}</div></>}
        {(tool?.id_field === "email" || !tool) && <><Lbl>Email address from</Lbl>
          <Pick label="Email address from" value={plan.map.email || plan.columns.find((c) => c.toLowerCase() === "email") || ""} placeholder="Choose a column" onChange={(v) => change({ map: { ...plan.map, email: v } })}
            options={plan.columns.map((c) => ({ value: c, label: label(c) }))} /></>}
        <Lbl>Company name from</Lbl>
        <Pick label="Company name from" value={plan.map.company_name || (plan.columns.includes("company_clean") ? "company_clean" : "company")} onChange={(v) => change({ map: { ...plan.map, company_name: v } })} options={plan.columns.map((c) => ({ value: c, label: label(c) }))} />
        <Lbl>{tool?.variables_hint || "Columns sent as custom variables"}</Lbl>
        <div className="cols">{plan.columns.filter((c) => !CORE_FIELDS.has(c)).map((c) => <Tick key={c} checked={plan.variables.includes(c)} onChange={(on) => change({ variables: on ? [...plan.variables, c] : plan.variables.filter((x) => x !== c) })}>{c}</Tick>)}</div>
        <p className="hint">{plan.rows.toLocaleString()} {contactWord}s from this run, without the rows you rejected{plan.without_email ? ` and ${plan.without_email} without ${tool?.id_field === "email" || !tool ? "an email" : `a ${tool.id_field.replace(/_/g, " ")}`}` : ""}. {tool?.notes ? `${tool.notes}. ` : ""}Sending the same rows again adds nothing.{plan.sent_before.length ? ` This run was sent ${plan.sent_before.length === 1 ? "once" : `${plan.sent_before.length} times`} before.` : ""}</p>
        {plan.blanked > 0 && <div className="callout warn"><b>{plan.blanked.toLocaleString()} {plan.blanked === 1 ? "row is" : "rows are"} left out, because the text was blanked</b>A check caught it, or it was rejected before. Write the text yourself to send {plan.blanked === 1 ? "it" : "them"}.</div>}
        {(plan.problem || error) && <Wrong>{plan.problem || error}</Wrong>}
      </>}
      <Foot><Button size="sm" onClick={onClose}>Cancel</Button>
        <Button size="sm" variant="primary" disabled={!plan?.target || !plan.rows || !!plan.problem} loading={busy} onClick={go}>{plan?.target ? `Send ${plan.rows.toLocaleString()} ${contactWord}s` : "Send"}</Button></Foot>
    </Dialog>
  );
}
