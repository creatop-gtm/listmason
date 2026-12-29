// The side panel: one cell with everything behind it, and one column with how it is made.

import { useEffect, useState } from "react";
import { ArrowClockwiseIcon, CaretDownIcon, CaretUpIcon, CheckIcon, PencilSimpleIcon, SlidersHorizontalIcon, XIcon } from "@phosphor-icons/react";
import type { ReviewChange, Row, RunData } from "./api";
import { ADD, checkSource, creditList, fieldKey, inTrouble, isJudge, label, money, REVIEW, shortSource, shortUrl, stepOf, unspentText, verdictOf } from "./lib";
import { missText } from "./Grid";
import { Button, IconButton, kindOfColumn, kindOfStep, Lbl, Linked, Logo, PanelHead, Tag, Template, TextArea, Tile, toneFor } from "./ui";

const RULES = new Set(["check", "normalize", "name_email"]);
/** "blitz.best_contact (https://...)" as "Blitz, best contact"; "anthropic:claude-haiku-5-5" as the model. */
const madeBy = (source: string) => {
  const text = shortSource(source);
  if (/^\w+:/.test(text)) return text.replace(/^\w+:/, "");
  const [provider, action] = text.split(".");
  return action ? `${label(provider)}, ${label(action).toLowerCase()}` : label(provider);
};

export type Selected = { row: number; col: string };

function KV({ k, children }: { k: React.ReactNode; children: React.ReactNode }) {
  return <><dt>{k}</dt><dd>{children}</dd></>;
}

// What a waterfall's record says of each step, in plain words.
const SAID: Record<string, string> = { none: "Nothing found", error: "Failed", found: "Found", "found, not checked": "Found, not checked" };

/** A waterfall's steps as they went: "Blitz: none". */
function Tried({ tried, foundBy }: { tried: string[]; foundBy?: string }) {
  return (
    <div className="box">
      {tried.map((line, i) => {
        const at = line.indexOf(":");
        const name = at > 0 ? line.slice(0, at).trim() : line;
        const said = at > 0 ? line.slice(at + 1).trim() : "";
        const kept = name === foundBy && !["none", "error"].includes(said);
        return <div key={i} className="step"><Logo name={name} size={22} /><span className="stepname">{name}</span>
          {kept ? <Tag tone={said === "risky" ? "warn" : "ok"} icon={<CheckIcon weight="bold" />}>{said === "risky" ? "Found, risky" : "Found"}</Tag>
            : <span className="stepsaid" title={said}>{SAID[said] || label(said) || "Nothing found"}</span>}</div>;
      })}
    </div>
  );
}

const refsIn = (config: Record<string, unknown>) => [...new Set([...JSON.stringify(config).matchAll(/\{\{\s*([^}|]+?)\s*(?:\|[^}]*)?\}\}/g)].map((m) => m[1]))];
const norm = (name: string) => name.toLowerCase().replace(/[^a-z0-9]/g, "");

/** What this cell read: the earlier columns and list fields its settings name. */
function MadeFrom({ data, row, config, go }: { data: RunData; row: Row; config: Record<string, unknown>; go: (col: string) => void }) {
  const parts = refsIn(config).map((ref) => {
    const step = data.steps.find((s) => norm(s.name) === norm(ref));
    if (step) return { key: step.name, name: label(step.name), kind: kindOfStep(step), text: row.cells[step.name]?.value || "" };
    const header = data.inputs.find((h) => norm(h) === norm(ref));
    return header ? { key: `in:${header}`, name: label(header), kind: kindOfColumn("input", { header }), text: row.inputs[header] || "" } : null;
  }).filter((p) => p !== null);
  if (!parts.length) return null;
  return <><Lbl>Made from</Lbl><div className="box">{parts.map((p) => (
    <button type="button" key={p.key} className="step link" onClick={() => go(p.key)}><Tile kind={p.kind} size="sm" /><span className="stepname">{p.name}<small>{p.text.replace(/\s+/g, " ").slice(0, 160) || "Empty"}</small></span></button>
  ))}</div></>;
}

export function CellPanel({ data, selected, live, save, onColumn, onCell, onStep, onRerun, onClose, left }: {
  data: RunData; selected: Selected | null; live: boolean; save: (change: ReviewChange) => Promise<void>;
  onColumn: (key: string) => void; onCell: (col: string) => void; onStep: (by: 1 | -1) => void;
  onRerun?: (col: string, row: number) => void; onClose: () => void; left: number;
}) {
  const row = data.rows.find((r) => r.row === selected?.row);
  const [note, setNote] = useState("");
  const [text, setText] = useState("");
  const editColumn = data.edit_column;
  const editCell = row && editColumn ? row.cells[editColumn] : undefined;
  // Each box resets only when its own saved value changes, so saving one never
  // throws away what is being typed in the other.
  useEffect(() => { setNote(row?.note || ""); }, [row?.row, row?.note]);
  useEffect(() => { setText(row?.edited ?? editCell?.value ?? ""); }, [row?.row, row?.edited, editCell?.value]);

  // A decision made with the mouse is the end of this row, so the details close. Taking one back leaves them open.
  const decide = (decision: "approve" | "reject") => {
    if (!row) return;
    const undo = row.decision === decision;
    save({ row: row.row, decision: undo ? "" : decision });
    if (!undo) onClose();
  };
  if (!row || !selected) return <><PanelHead kind={kindOfColumn("input")} title="Nothing picked"><IconButton icon={XIcon} label="Close" onClick={onClose} /></PanelHead><div className="pbody"><p className="hint">Click a cell to see everything about it here. The arrow keys move between cells.</p></div></>;

  // A field's column shows its step: the whole cell, with the field picked out.
  const pickedField = fieldKey(selected.col)?.field;
  const step = data.steps.find((s) => s.name === stepOf(selected.col));
  const cell = step ? row.cells[step.name] : undefined;
  const inputKey = selected.col.startsWith("in:") ? selected.col.slice(3) : null;
  const who = row.inputs[data.shown_inputs[0]] || "";
  const editStep = data.steps.find((s) => s.name === editColumn);
  const draftName = editStep?.type === "check" ? checkSource(editStep) : null;
  const draft = draftName ? row.cells[draftName]?.value : "";
  const blanked = editCell && !editCell.value?.trim() && editCell.fields?.flags;
  // The text a review signs off is edited right where it is read.
  const editsHere = !live && !!editColumn && (step?.name === editColumn || step?.name === draftName || selected.col === REVIEW);
  const changed = text !== (row.edited ?? editCell?.value ?? "");
  const fields = Object.entries(cell?.fields || {}).filter(([k, v]) => String(v ?? "").trim() && k !== "tried"
    && !(step?.type === "check" && (k === "flags" || k === "notes")) && !(step && isJudge(step) && (k === "verdict" || k === "reason")));

  return (
    <>
      <PanelHead kind={step ? kindOfStep(step) : inputKey ? kindOfColumn("input", { header: inputKey }) : kindOfColumn("review")}
        title={step ? label(step.name) : inputKey ? label(inputKey) : "Your review"} sub={`${who.replace(/,$/, "")}${who ? ", " : ""}row ${row.row}`}>
        <IconButton icon={CaretUpIcon} label="Row above" onClick={() => onStep(-1)} />
        <IconButton icon={CaretDownIcon} label="Row below" onClick={() => onStep(1)} />
        <IconButton icon={XIcon} label="Close" onClick={onClose} />
      </PanelHead>
      <div className="pbody">
        {inputKey && <>
          <p className="val">{row.inputs[inputKey] ? <Linked text={row.inputs[inputKey]} column={inputKey} /> : <span className="muted">Empty</span>}</p>
          <Lbl>Everything from your list</Lbl>
          <dl className="kv">{data.inputs.filter((h) => row.inputs[h]).map((h) => <KV key={h} k={label(h)}><Linked text={row.inputs[h]} column={h} /></KV>)}</dl>
        </>}

        {step && !cell && <p className="val muted">{live ? "Not filled yet. It shows here as soon as the run gets to it." : "Not run yet."}</p>}
        {step && cell && <>
          {isJudge(step) ? (
            <div><Tag tone={toneFor(verdictOf(cell))}>{label(cell.fields?.verdict || cell.value || "skipped")}</Tag>{cell.fields?.reason && <p className="val gap">{cell.fields.reason}</p>}</div>
          ) : step.type === "check" && !cell.value?.trim() && cell.fields?.flags ? (
            <div className="callout warn"><b>Blanked by this check</b>{cell.fields.notes || cell.fields.flags}</div>
          ) : cell.value?.trim() ? (editsHere && (step.name === editColumn || cell.value.trim() === (row.edited ?? editCell?.value ?? "").trim()) ? null : <p className="val"><Linked text={cell.value} column={step.name} /></p>
          ) : cell.status === "error" ? (
            <div className="callout bad"><b>This cell failed</b>{cell.error}</div>
          ) : (
            <p className="val muted">{cell.status === "skipped" ? `Skipped${cell.error ? `: ${cell.error}` : ""}.` : cell.status === "not_run" ? `Not run: ${cell.error}.`
              : step.type === "enrich" || step.type === "waterfall" ? `${missText(step)}.` : step.type === "ai" ? "The model answered SKIP, so this is left empty." : "Empty."}</p>
          )}
          {step.type === "check" && cell.value?.trim() && cell.fields?.flags && <div className="callout warn"><b>Passed with a warning</b>{cell.fields.notes}</div>}
        </>}

        {editsHere && <>
          {blanked && draft && !row.edited && <>
            <Lbl>The draft that was blanked</Lbl>
            <p className="val">{draft}</p>
            <Button size="sm" className="gap" onClick={() => { save({ row: row.row, text: draft, decision: "approve" }); onClose(); }}>Use it as written and approve</Button>
          </>}
          <Lbl aside={row.edited ? <Tag tone="plain">Your text</Tag> : null}>The text that will be used</Lbl>
          <TextArea label="The text that will be used" rows={5} value={text} onChange={setText} placeholder="Write your own text" />
          {changed && <div className="btns"><Button size="sm" variant="primary" onClick={() => save({ row: row.row, text })}>Save text</Button><Button size="sm" variant="ghost" onClick={() => setText(row.edited ?? editCell?.value ?? "")}>Undo</Button></div>}
        </>}

        {step && cell && <>
          {cell.tried?.length ? <><Lbl>Who was asked</Lbl><Tried tried={cell.tried} foundBy={cell.value?.trim() ? cell.fields?.found_by : undefined} /></> : null}
          <MadeFrom data={data} row={row} config={step.config} go={onCell} />
          {fields.length > 0 && <><Lbl>Everything it returned</Lbl><dl className="kv">{fields.map(([k, v]) => <KV key={k} k={pickedField === k ? <b>{label(k)}</b> : label(k)}><Linked text={String(v)} column={k} /></KV>)}</dl></>}
          <Lbl>Details</Lbl>
          <dl className="kv">
            {RULES.has(step.type) ? <KV k="Made by">Fixed rules, no model</KV> : step.type === "fetch" ? cell.source && <KV k="Page"><Linked text={cell.source} column="page">{shortUrl(cell.source)}</Linked></KV>
              : cell.source && <KV k="Made by"><span className="withlogo"><Logo name={cell.source} />{madeBy(cell.source)}</span></KV>}
            <KV k="Cost">{[cell.cost ? money(cell.cost, 5) : "", ...creditList(cell.credits, data.summary.credit_names)].filter(Boolean).join(", ") || (cell.cached ? "Nothing this run, remembered from an earlier one" : unspentText(step, {}))}</KV>
            {cell.tokens_in != null && <KV k="Tokens">{cell.tokens_in.toLocaleString()} in, {(cell.tokens_out || 0).toLocaleString()} out</KV>}
            {cell.chars != null && <KV k="Read">{cell.chars.toLocaleString()} characters</KV>}
            {cell.ms != null && <KV k="Took">{(cell.ms / 1000).toFixed(1)} seconds</KV>}
            {cell.truncated && <KV k="Cut off">Yes, at the token limit</KV>}
          </dl>
          <div className="btns">
            <Button size="sm" icon={SlidersHorizontalIcon} onClick={() => onColumn(step.name)}>How this column works</Button>
            {onRerun && !RULES.has(step.type) && <Button size="sm" icon={ArrowClockwiseIcon} onClick={() => onRerun(step.name, row.row)}>Run again</Button>}
          </div>
        </>}

        {!live && editColumn && <>
          <Lbl>Note</Lbl>
          <TextArea label="Note" rows={2} value={note} onChange={setNote} onBlur={() => { if (note !== row.note) save({ row: row.row, note }); }} placeholder="Why, in your words. Saved when you click away." />
        </>}
      </div>
      {!live && editColumn && (
        <div className="pfoot">
          <Button size="sm" icon={XIcon} className={row.decision === "reject" ? "is-no" : ""} onClick={() => decide("reject")}>Reject<kbd>R</kbd></Button>
          <Button size="sm" icon={CheckIcon} className={row.decision === "approve" ? "is-ok" : ""} onClick={() => decide("approve")}>Approve<kbd>A</kbd></Button>
          <span className="sp" /><span className="muted small">{left ? `${left.toLocaleString()} left` : "All reviewed"}</span>
        </div>
      )}
    </>
  );
}

const WHAT: Record<string, string> = {
  fetch: "Reads a web page and keeps its main text. No model, so it costs nothing.",
  ai: "Sends one prompt to a model for each row. The picked-out parts change from row to row.",
  http: "Calls an API and takes values out of the answer.",
  verify: "Checks whether an email address is safe to send to.",
  enrich: "Looks something up with one data provider.",
  waterfall: "Asks providers in order and stops at the first answer it keeps.",
  name_email: "Checks that the name on the row matches its email address. No model, so it costs nothing.",
  written: "Holds text an agent or a person wrote outside a run.",
  check: "Applies fixed rules to text another step wrote. No model, so it costs nothing. A row that fails is left blank, with the reason.",
  normalize: "Cleans a company name the way a person writes it: no Inc., no LLC, no brackets. No model, so it costs nothing.",
};

export function ColumnPanel({ data, columnKey, onEdit, onClose }: { data: RunData; columnKey: string | null; onEdit?: () => void; onClose: () => void }) {
  const close = <IconButton icon={XIcon} label="Close" onClick={onClose} />;
  if (columnKey === REVIEW) {
    const a = data.rows.filter((r) => r.decision === "approve").length, j = data.rows.filter((r) => r.decision === "reject").length;
    return <><PanelHead kind={kindOfColumn("review")} title="Your review" sub={`${a} approved, ${j} rejected, ${data.rows.length - a - j} to go`}>{close}</PanelHead>
      <div className="pbody"><p className="hint">Each decision, edit, and note is saved as you make it. Edits replace the text in later runs of this table, and a rejection blanks the row for as long as the run would write the same text.</p>
        <p className="hint">With a cell picked, press <kbd>A</kbd> to approve or <kbd>R</kbd> to reject, and it moves on to the next row by itself. <kbd>C</kbd> clears a decision. With several rows selected, the keys are for all of them.</p></div></>;
  }
  if (columnKey?.startsWith("in:")) {
    const name = columnKey.slice(3);
    return <><PanelHead kind={kindOfColumn("input", { header: name })} title={label(name)} sub={`From your list, ${data.list}`}>{close}</PanelHead>
      <div className="pbody"><p className="hint">This column comes from the list the run read. ListMason never changes that file.</p></div></>;
  }
  const step = columnKey && columnKey !== ADD ? data.steps.find((s) => s.name === stepOf(columnKey)) : undefined;
  if (!step) return <><PanelHead kind={kindOfColumn("input")} title="No column picked">{close}</PanelHead><div className="pbody"><p className="hint">Pick a column heading to see how it is made.</p></div></>;
  const stats = step.stats || {};
  const texts = Object.entries(step.config).filter(([, v]) => typeof v === "string" && ((v as string).length > 120 || (v as string).includes("\n")));
  const settings = Object.entries(step.config).filter(([k, v]) => !texts.some(([t]) => t === k) && k !== "keep" && !(v && typeof v === "object" && k === "steps"));
  const steps = Array.isArray(step.config.steps) ? step.config.steps as (string | { use: string; off?: boolean })[] : [];
  const perThousand = (stats.cost_usd || 0) / Math.max(1, data.summary.rows_processed) * 1000;
  const blanked = data.rows.filter((r) => inTrouble(r.cells[step.name]) === "blanked").length;
  return (
    <>
      <PanelHead kind={kindOfStep(step)} title={label(step.name)} sub={[label(step.type), step.model, step.config.thinking ? "thinking on" : ""].filter(Boolean).join(", ")}>{close}</PanelHead>
      <div className="pbody">
        <p className="hint first">{WHAT[step.type] || ""}{step.kept ? "" : " Later steps read it, and it stays out of the finished file."}</p>
        {steps.length > 0 && <><Lbl>Providers, in order</Lbl><div className="box">{steps.map((s, i) => {
          const use = typeof s === "string" ? s : s.use, off = typeof s !== "string" && s.off;
          return <div key={i} className={`step${off ? " off" : ""}`}><Logo name={use.split(".")[0]} size={22} /><span className="stepname">{label(use.split(".")[0])}<small>{label(use.split(".")[1] || "")}</small></span>{off && <span className="stepsaid">Off</span>}</div>;
        })}</div></>}
        {texts.map(([k, v]) => (
          <div key={k}><Lbl aside={<span className="muted small">{(v as string).split(/\s+/).filter(Boolean).length.toLocaleString()} words</span>}>{k === "system" ? "Instructions" : k === "prompt" ? "Prompt for each row" : label(k)}</Lbl>
            <div className="prompt"><Template text={v as string} /></div></div>
        ))}
        {data.summary.mode !== "list" && <><Lbl>This run</Lbl>
          <dl className="kv">
            <KV k="Filled">{(stats.ok ?? 0).toLocaleString()} of {data.rows.length.toLocaleString()}</KV>
            {!!stats.empty && <KV k="Left blank">{stats.empty.toLocaleString()}</KV>}
            {!!stats.skipped && <KV k="Skipped">{stats.skipped.toLocaleString()}</KV>}
            {!!stats.error && <KV k="Failed">{stats.error.toLocaleString()}</KV>}
            {!!blanked && <KV k="Blanked by a check">{blanked.toLocaleString()}</KV>}
            {!!stats.truncated && <KV k="Cut off">{stats.truncated}</KV>}
            <KV k="Cost">{[stats.cost_usd ? `${money(stats.cost_usd)}, about ${money(perThousand, 2)} per 1,000 rows` : "", ...creditList(stats.credits, data.summary.credit_names)].filter(Boolean).join(", ") || unspentText(step, stats)}</KV>
            {!!stats.flags?.length && <KV k="Flags">{stats.flags.map((f) => `${label(f.flag)} ${f.count}`).join(", ")}</KV>}
          </dl></>}
        {settings.length > 0 && <><Lbl>Settings</Lbl><dl className="kv">{settings.map(([k, v]) => <KV key={k} k={label(k)}><Template text={typeof v === "string" ? v : Array.isArray(v) ? v.join(", ") : v && typeof v === "object" ? Object.entries(v).map(([a, b]) => `${label(a)}: ${b}`).join(", ") : String(v)} /></KV>)}</dl></>}
      </div>
      {onEdit && <div className="pfoot"><Button size="sm" variant="primary" icon={PencilSimpleIcon} onClick={onEdit}>Edit this column</Button></div>}
    </>
  );
}
