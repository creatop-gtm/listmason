// Adding a column by what it does: a picker grouped by job, a panel for finding
// and enriching (one provider, or a waterfall of them), and a panel for verifying
// an email. Every other column type keeps the settings editor in ColumnEditor.tsx.

import { useMemo, useState } from "react";
import { ArrowLeftIcon, CaretDownIcon, CaretUpIcon, CopyIcon, DotsSixVerticalIcon, MagnifyingGlassIcon, PlugsIcon, XIcon, type Icon } from "@phosphor-icons/react";
import { changeColumn, saveKey, type ProviderInfo, type SpecData } from "./api";
import { label } from "./lib";
import { Button, cx, DropdownMenu, IconButton, kindOfColumn, Lbl, Logo, PanelHead, Pick, say, Section, Tag, TextBox, Tick, Tile, Toggle, type Tone } from "./ui";

type Sample = Record<string, string>;
type Saved = (run: boolean) => void;

const slug = (text: string) => text.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").replace(/^(\d)/, "c_$1");

// ---------------------------------------------------------------------------
// What a column is, for routing in App
// ---------------------------------------------------------------------------

/** "job:<job>" or "verify" when the new panels handle this column, else null. */
export function builderFor(spec: SpecData, type: string | undefined, config: Record<string, unknown> | undefined): string | null {
  if (!type) return null;
  if (type === "verify") return "verify";
  if (type === "waterfall") return `job:${String(config?.job || "work_email")}`;
  if (type === "enrich" && config) {
    const job = spec.providers?.[String(config.provider)]?.actions[String(config.action)]?.job;
    if (job && spec.jobs?.[job] && !spec.jobs[job].waterfall && job !== "verify_email") return `job:${job}`;
  }
  return null;
}

// ---------------------------------------------------------------------------
// Shared pieces
// ---------------------------------------------------------------------------

type Action = {
  use: string; provider: string; action: string; info: ProviderInfo; doc: string;
  inputs: string[]; optional: string[]; fields: string[]; tested: string;
};

function actionsFor(spec: SpecData, job: string): Action[] {
  const out: Action[] = [];
  for (const [p, info] of Object.entries(spec.providers || {})) {
    for (const [a, act] of Object.entries(info.actions)) {
      if (act.job === job) out.push({ use: `${p}.${a}`, provider: p, action: a, info, doc: act.doc, inputs: act.inputs,
        optional: act.optional, fields: act.fields || [], tested: act.tested });
    }
  }
  return out;
}

const PRICE_ORDER = { free: 0, plan: 1, credits: 2 } as const;

/** Apollo first, as the one most people have. Then keys set, then free, a monthly plan, credits; tested before not. */
function defaultOrder(actions: Action[]): Action[] {
  return [...actions].sort((a, b) =>
    Number(b.provider === "apollo") - Number(a.provider === "apollo")
    || Number(b.info.key_set) - Number(a.info.key_set)
    || PRICE_ORDER[a.info.pricing] - PRICE_ORDER[b.info.pricing]
    || Number(!!b.tested) - Number(!!a.tested)
    || a.info.name.localeCompare(b.info.name));
}

function priceText(info: ProviderInfo): string {
  if (info.cost_per_hit > 0) return `$${info.cost_per_hit} a find`;
  return info.pricing === "free" ? "Free" : info.pricing === "plan" ? "Monthly plan" : "Uses credits";
}

const fromWhat = (inputs: string[]) => {
  if (!inputs.length) return "From any of its inputs";
  const words: Record<string, string> = { linkedin_url: "LinkedIn URL", email: "email", first_name: "first name", last_name: "last name",
    full_name: "name", domain: "domain", company: "company", website: "website", company_linkedin_url: "company LinkedIn", titles: "titles",
    company_name: "company name" };
  return "From " + inputs.map((i) => words[i] || label(i)).join(", ").replace(/, ([^,]*)$/, " and $1");
};

/** What a provider needs and how it charges, shown on hover so the list stays names and switches. */
const onHover = (a: Action) => `${fromWhat(a.inputs)}, ${priceText(a.info).toLowerCase()}`;

// Headers an input is usually found under, most likely first.
const INPUT_HEADERS: Record<string, string[]> = {
  domain: ["website", "domain", "company_website", "company domain", "company_domain", "company website", "url"],
  linkedin_url: ["linkedin_url", "linkedin", "person_linkedin_url", "linkedin url", "profile_url"],
  company_linkedin_url: ["company_linkedin_url", "company_linkedin", "company linkedin url", "company linkedin"],
  email: ["email", "work_email", "email address"],
  first_name: ["first_name", "first name", "firstname"],
  last_name: ["last_name", "last name", "lastname"],
  full_name: ["name", "full_name", "full name"],
  company: ["company", "company_name", "company name", "organization"],
  company_name: ["company_name", "company", "company name"],
  website: ["website", "domain", "company_website"],
  job_title: ["title", "job_title", "job title"],
};
const INPUT_ORDER = ["linkedin_url", "email", "first_name", "last_name", "full_name", "domain", "company", "company_name",
  "company_linkedin_url", "website", "job_title", "titles", "fallback_titles", "exclude_titles", "location"];
const INPUT_LABEL: Record<string, string> = { linkedin_url: "LinkedIn URL", company_linkedin_url: "Company LinkedIn URL",
  domain: "Company website or domain", company: "Company name", first_name: "First name", last_name: "Last name",
  full_name: "Full name", email: "Email", titles: "Job titles, in order", fallback_titles: "If none, these titles",
  exclude_titles: "Leave out these titles", job_title: "Job title", company_name: "Company name", website: "Website" };
// In a waterfall these are filled from the others when the list has no column for them.
const DERIVED = new Set(["full_name", "website", "company_name"]);

const ADDRESS = /^(https?:\/\/)?[^\s/@]+\.[^\s/@]{2,}(\/\S*)?$/i;

/** The column an input is most likely in. A "website" column often holds the page's text, not its address,
    so a website is only taken from a column whose cell looks like one, or is empty. */
function guessColumn(input: string, columns: string[], sample: Sample): string {
  const wanted = INPUT_HEADERS[input] || [input];
  const fits = (c: string) => (input !== "domain" && input !== "website") || !sample[c]?.trim() || ADDRESS.test(sample[c].trim());
  return wanted.map((w) => columns.find((c) => c.toLowerCase() === w && fits(c))).find(Boolean) || "";
}

/** "{{website}}" → "website"; anything else is free text. */
const refOf = (value: unknown) => {
  const m = typeof value === "string" ? value.match(/^\{\{\s*([^{}|]+?)\s*\}\}$/) : null;
  return m ? m[1] : "";
};

function ColumnPick({ value, columns, sample, onChange, placeholder, label: name }: {
  value: string; columns: string[]; sample: Sample; onChange: (v: string) => void; placeholder?: string; label: string;
}) {
  const ref = refOf(value);
  const free = value && !ref;
  return <Pick label={name} value={free ? "__text" : ref} onChange={(v) => onChange(v === "__text" ? value : v ? `{{${v}}}` : "")} placeholder={placeholder}
    options={[{ value: "", label: placeholder || "Not used" }, ...columns.map((c) => ({ value: c, label: label(c), hint: sample[c]?.replace(/\s+/g, " ").slice(0, 40) })), ...(free ? [{ value: "__text", label: `Written: ${value}` }] : [])]} />;
}

/** Nothing when the key is there, or a button that takes the key and keeps it in ~/.listmason/.env. */
function KeyTag({ set, envName, label: name, onSaved }: { set: boolean; envName: string; label: string; onSaved: () => void }) {
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const [err, setErr] = useState("");
  if (set) return null;
  if (!open) return <button type="button" className="addkey" title={`Add your ${name} key (${envName})`} onClick={(e) => { e.preventDefault(); e.stopPropagation(); setOpen(true); }}>Add key</button>;
  const save = async () => {
    try { await saveKey(envName, value); setOpen(false); setValue(""); say(`${name} key saved`); onSaved(); } catch (e) { setErr((e as Error).message); }
  };
  return (
    <span className="keyform" onClick={(e) => e.stopPropagation()}>
      <TextBox type="password" autoFocus label={`${name} API key`} value={value} placeholder={`${name} API key`} onChange={setValue} onEnter={save} onEscape={() => setOpen(false)} />
      <Button size="sm" disabled={!value.trim()} onClick={save}>Save</Button>
      <small>{err || `Kept on this computer in ~/.listmason/.env, for every table.`}</small>
    </span>
  );
}

/** The heading of a column being made or changed, with the way back and out. */
function BuilderHead({ kind, title, sub, onBack, onClose }: { kind: [Icon, Tone]; title: string; sub: string; onBack?: () => void; onClose: () => void }) {
  return <>{onBack && <button type="button" className="backline" onClick={onBack}><ArrowLeftIcon />All functions</button>}
    <PanelHead kind={kind} title={title} sub={sub}><IconButton icon={XIcon} label="Close" onClick={onClose} /></PanelHead></>;
}

function Footer({ spec, chip, saving, disabled, save }: {
  spec: SpecData; chip: string; saving: boolean; disabled: boolean; save: (run: boolean) => void;
}) {
  const rows = Math.min(spec.sample_rows, spec.list_rows);
  return (
    <div className="pfoot">
      <span className="muted small ell" title={chip}>{chip}</span><span className="sp" />
      <span className="split">
        <Button size="sm" variant="primary" disabled={saving || disabled} loading={saving} onClick={() => save(true)}>Save and run {rows} rows</Button>
        <DropdownMenu>
          <DropdownMenu.Trigger render={<Button size="sm" variant="primary" shape="square" aria-label="More ways to save" disabled={saving || disabled}><CaretDownIcon weight="bold" /></Button>} />
          <DropdownMenu.Content align="end" className="menu"><DropdownMenu.Item onClick={() => save(false)}>Save without running</DropdownMenu.Item></DropdownMenu.Content>
        </DropdownMenu>
      </span>
    </div>
  );
}

export function Problems({ problems }: { problems: string[] }) {
  return problems.length ? <div className="callout bad" role="alert"><b>Not saved</b>{problems.map((p, i) => <p key={i}>{p}</p>)}</div> : null;
}

function useSave(spec: SpecData, existing: boolean, name: string, index: number, onSaved: Saved) {
  const [saving, setSaving] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);
  const save = async (column: Record<string, unknown>, run: boolean) => {
    setSaving(true); setProblems([]);
    try {
      if (existing) await changeColumn(spec.table, { op: "update", name, column });
      else await changeColumn(spec.table, { op: "insert", index, column: { name, ...column } });
      onSaved(run);
    } catch (e) {
      const err = e as Error & { problems?: string[] };
      setProblems(err.problems?.length ? err.problems : [err.message]);
    } finally {
      setSaving(false);
    }
  };
  return { saving, problems, save };
}

// Settings these panels do not show, kept as they were when a column is edited.
function carried(config: Record<string, unknown>, shown: string[]): Record<string, unknown> {
  return Object.fromEntries(Object.entries(config).filter(([k]) => !shown.includes(k)));
}

// ---------------------------------------------------------------------------
// The picker
// ---------------------------------------------------------------------------

type PickItem = { key: string; kind: [Icon, Tone]; title: string; doc: string; logos?: string[]; tail?: string; words: string };

export function AddPicker({ spec, before, onPick, onCancel }: {
  spec: SpecData; before: string | null; onPick: (preset: string) => void; onCancel: () => void;
}) {
  const [q, setQ] = useState("");
  const groups = useMemo(() => {
    const byGroup: Record<string, PickItem[]> = { Find: [], Enrich: [], "Write and read": [], Check: [], Connect: [] };
    for (const [job, info] of Object.entries(spec.jobs || {})) {
      if (job === "verify_email") continue;
      const acts = actionsFor(spec, job);
      if (!acts.length) continue;
      const names = [...new Set(defaultOrder(acts).map((a) => a.info.name))];
      byGroup[info.group]?.push({ key: `job:${job}`, kind: kindOfColumn("waterfall", { job }), title: info.label, doc: info.doc, logos: names, words: `${info.label} ${info.doc} ${names.join(" ")}` });
    }
    const verifiers = ["DeBounce", ...Object.values(spec.providers || {}).filter((p) => p.kinds.includes("verify")).map((p) => p.name)];
    byGroup["Write and read"].push(
      { key: "ai", kind: kindOfColumn("ai"), title: "AI prompt", doc: "One prompt for each row, any model", logos: ["Anthropic", "OpenAI"], words: "ai prompt gpt claude write research score" },
      { key: "fetch", kind: kindOfColumn("fetch"), title: "Read a website", doc: "The main text of a page", tail: "Free", words: "fetch scrape website page read" });
    byGroup.Check.push(
      { key: "verify", kind: kindOfColumn("verify"), title: "Verify email", doc: "Safe, risky, invalid, or unknown", logos: verifiers, words: `verify validate bounce ${verifiers.join(" ")}` },
      { key: "check", kind: kindOfColumn("check"), title: "Check copy", doc: "Your rules, on text another column wrote", tail: "Free", words: "check copy rules guard banned" },
      { key: "name_email", kind: kindOfColumn("name_email"), title: "Name matches the email", doc: "Catches a colleague's or a shared address", tail: "Free", words: "name email match" },
      { key: "normalize", kind: kindOfColumn("normalize"), title: "Clean company name", doc: "As a person would write it", tail: "Free", words: "normalize clean company name" });
    byGroup.Connect.push(
      { key: "http", kind: kindOfColumn("http"), title: "Call an API", doc: "One request for each row", words: "http api call request webhook" },
      { key: "enrich", kind: kindOfColumn("enrich"), title: "Any provider lookup", doc: "Everything your providers can do", words: `enrich provider action ${Object.values(spec.providers || {}).map((p) => p.name).join(" ")}` },
      { key: "guide:provider", kind: [PlugsIcon, "api"], title: "Add your own provider", doc: "One that is not listed. Your agent can write it", words: "add new own custom provider integration verifier missing" });
    return byGroup;
  }, [spec]);
  const words = q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const hit = (item: PickItem) => words.every((w) => `${item.title} ${item.doc} ${item.words}`.toLowerCase().includes(w));
  const found = Object.values(groups).flat().filter(hit);
  return (
    <>
      <div className="phead"><div className="ptitle"><h2>Add a column</h2><p>Goes {before ? `after ${label(before)}` : "first"}</p></div><IconButton icon={XIcon} label="Close" onClick={onCancel} /></div>
      <div className="psearch"><MagnifyingGlassIcon /><input autoFocus value={q} aria-label="Search what a column can do" placeholder="Search email, phone, website, Blitz" onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter" && found.length === 1) onPick(found[0].key); }} /></div>
      <div className="pbody picker">
        {Object.entries(groups).map(([group, items]) => {
          const shown = items.filter(hit);
          return shown.length ? <section key={group}><h3>{group}</h3>{shown.map((item) => (
            <button type="button" key={item.key} className="popt" onClick={() => onPick(item.key)}><Tile kind={item.kind} /><span className="ptext"><b>{item.title}</b><small>{item.doc}</small></span>
              {item.logos && <span className="logos" title={item.logos.join(", ")}>{item.logos.slice(0, 3).map((n) => <Logo key={n} name={n} size={20} />)}{item.logos.length > 3 && <small>+{item.logos.length - 3}</small>}</span>}
              {item.tail && <span className="ptail">{item.tail}</span>}</button>))}</section> : null;
        })}
        {!found.length && <p className="hint">Nothing by that name. <button type="button" className="inline" onClick={() => onPick("guide:provider")}>Add your own provider</button></p>}
      </div>
    </>
  );
}

// ---------------------------------------------------------------------------
// Adding your own provider
// ---------------------------------------------------------------------------

export function ProviderGuide({ spec, onBack, onClose }: { spec: SpecData; onBack: () => void; onClose: () => void }) {
  const yours = Object.entries(spec.providers || {}).filter(([, p]) => p.source === "yours");
  const prompt = `Add the provider PROVIDER_NAME to ListMason: read docs/providers.md, start a file with \`listmason providers --new PROVIDER_NAME\` (it goes in ${spec.user_providers_dir}), fill it in from the provider's API docs with one action per lookup and a job on each, check it with \`listmason providers PROVIDER_NAME\`, then sample it on a few rows of a table, one of which should miss.`;
  const copy = async () => { try { await navigator.clipboard.writeText(prompt); say("Copied"); } catch { say("Could not copy. Select the text instead", true); } };
  return (
    <>
      <BuilderHead kind={[PlugsIcon, "api"]} title="Add your own provider" sub="A data provider or verifier that is not listed" onBack={onBack} onClose={onClose} />
      <div className="pbody">
        <p className="hint first">A provider is one small file, written from its API docs. Once it is in your folder it shows up here and in waterfalls, and updates never overwrite it.</p>
        <Lbl>Ask your agent</Lbl>
        <div className="prompt">{prompt}</div>
        <Button size="sm" className="gap" icon={CopyIcon} onClick={copy}>Copy</Button>
        <p className="hint">Replace PROVIDER_NAME first. To start it yourself, run <code>listmason providers --new NAME</code>.</p>
        <Lbl>Your providers folder</Lbl>
        <div className="prompt">{spec.user_providers_dir}</div>
        {yours.length > 0 && <><Lbl>Yours</Lbl><div className="box">{yours.map(([n, p]) => <div key={n} className="step"><Logo name={p.name} size={22} /><span className="stepname">{p.name}<small>{Object.keys(p.actions).length} {Object.keys(p.actions).length === 1 ? "lookup" : "lookups"}</small></span>
          {p.tested ? <Tag tone="ok">Tested</Tag> : <Tag tone="warn">Not tested</Tag>}</div>)}</div></>}
      </div>
    </>
  );
}

// ---------------------------------------------------------------------------
// Find and enrich
// ---------------------------------------------------------------------------

type Step = { use: string; on: boolean };

export function JobEditor({ spec, name, index, job, sample, onSaved, onCancel, onBack, reload }: {
  spec: SpecData; name: string | null; index?: number; job: string; sample: Sample; onSaved: Saved; onCancel: () => void; onBack?: () => void; reload: () => void;
}) {
  const existing = spec.columns.find((c) => c.name === name);
  const config = existing?.config || {};
  const position = existing ? spec.columns.indexOf(existing) : Math.max(0, Math.min(index ?? spec.columns.length, spec.columns.length));
  const earlier = spec.columns.slice(0, position).map((c) => c.name);
  const columns = [...spec.headers, ...earlier];
  const info = spec.jobs[job];
  const waterfallJob = !!info?.waterfall;
  const actions = useMemo(() => defaultOrder(actionsFor(spec, job)), [spec, job]);
  const byUse = Object.fromEntries(actions.map((a) => [a.use, a]));

  // The inputs any of this job's actions takes, in a sensible order.
  const allInputs = useMemo(() => {
    const set = new Set<string>();
    actions.forEach((a) => [...a.inputs, ...a.optional].forEach((i) => set.add(i)));
    let list = [...set].sort((a, b) => (INPUT_ORDER.indexOf(a) + 1 || 99) - (INPUT_ORDER.indexOf(b) + 1 || 99));
    if (waterfallJob && set.has("first_name") && set.has("domain")) list = list.filter((i) => !DERIVED.has(i));
    return list;
  }, [actions, waterfallJob]);

  const [colName, setColName] = useState(name || slug(info?.label || job));
  const [inputs, setInputs] = useState<Record<string, string>>(() => {
    const given = (existing?.type === "waterfall" ? (config.inputs as Record<string, string>) : config) || {};
    return Object.fromEntries(allInputs.map((i) => [i, typeof given[i] === "string" ? String(given[i])
      : existing ? "" : (guessColumn(i, columns, sample) ? `{{${guessColumn(i, columns, sample)}}}` : "")]));
  });
  const [steps, setSteps] = useState<Step[]>(() => {
    if (existing?.type === "waterfall") {
      const saved = (config.steps as unknown[] || []).map((s) => typeof s === "string" ? { use: s, on: true }
        : { use: String((s as Record<string, unknown>).use), on: !(s as Record<string, unknown>).off });
      const rest = actions.filter((a) => !saved.some((s) => s.use === a.use)).map((a) => ({ use: a.use, on: false }));
      return [...saved, ...rest];
    }
    // Switched on to start: providers with a key that have been tested live.
    return actions.map((a) => ({ use: a.use, on: a.info.key_set && !!a.tested }));
  });
  const [single, setSingle] = useState(() => existing?.type === "enrich" ? `${config.provider}.${config.action}`
    : (actions.find((a) => a.info.key_set) || actions[0])?.use || "");
  const [chain, setChain] = useState(() => existing?.type === "waterfall" ? (config.steps as unknown[] || []).length > 1 || !existing : true);
  const [verifyOn, setVerifyOn] = useState(() => existing ? !!config.verify : !!info?.verify);
  const verifierNames = ["debounce", ...Object.entries(spec.providers || {}).filter(([, p]) => p.kinds.includes("verify")).map(([n]) => n)];
  const keyed = (v: string) => v === "debounce" ? spec.debounce_key_set : !!spec.providers?.[v]?.key_set;
  const [verifier, setVerifier] = useState(() => String(config.verify || verifierNames.find(keyed) || "debounce"));
  const [accept, setAccept] = useState(String(config.accept || "safe"));
  const [cost, setCost] = useState(config.cost_per_check != null ? String(config.cost_per_check) : verifier === "debounce" ? "0.0015" : "");
  const singleAct = byUse[single];
  const fieldChoices = waterfallJob ? ["found_by", "tried", ...(verifyOn && info?.verify ? ["check", "check_reason"] : [])] : singleAct?.fields || [];
  const [outputs, setOutputs] = useState<Set<string>>(() => new Set(Array.isArray(config.outputs) ? config.outputs as string[]
    : waterfallJob ? ["found_by", "check"] : (singleAct?.fields || [])));
  const filled = Array.isArray(config.skip_if_filled) ? String((config.skip_if_filled as string[])[0] || "") : "";
  const [onlyEmpty, setOnlyEmpty] = useState(filled);
  const { saving, problems, save } = useSave(spec, !!existing, existing ? existing.name : colName, position, onSaved);

  const onSteps = steps.filter((s) => s.on && byUse[s.use]);
  const used = waterfallJob ? (chain ? onSteps : onSteps.slice(0, 1)) : [];
  const missingKeys = waterfallJob ? used.filter((s) => !byUse[s.use].info.key_set).map((s) => byUse[s.use].info.name)
    : singleAct && !singleAct.info.key_set ? [singleAct.info.name] : [];

  const move = (from: number, to: number) => {
    if (to < 0 || to >= steps.length) return;
    const next = [...steps]; const [s] = next.splice(from, 1); next.splice(to, 0, s); setSteps(next);
  };
  const [drag, setDrag] = useState<number | null>(null);

  const chipText = () => {
    if (!waterfallJob) return singleAct ? priceText(singleAct.info) : "";
    const credit = used.some((s) => byUse[s.use].info.pricing === "credits");
    const check = verifyOn && info?.verify && cost ? `$${cost} a check` : "";
    return [credit ? "Uses credits" : "", check].filter(Boolean).join(", ") || "Free per row";
  };

  const build = (): Record<string, unknown> => {
    const keep = carried(config, ["job", "inputs", "steps", "verify", "accept", "cost_per_check", "outputs", "skip_if_filled",
      "provider", "action", ...allInputs, ...actions.flatMap((a) => [...a.inputs, ...a.optional])]);
    const chosen = [...outputs].filter((o) => fieldChoices.includes(o));
    const base: Record<string, unknown> = { ...keep };
    if (onlyEmpty) base.skip_if_filled = [onlyEmpty];
    if (waterfallJob) {
      const given = Object.fromEntries(Object.entries(inputs).filter(([, v]) => v.trim()));
      const out: Record<string, unknown> = { type: "waterfall", job, inputs: given,
        steps: chain ? steps.filter((s) => byUse[s.use]).map((s) => s.on ? s.use : { use: s.use, off: true })
          : onSteps.slice(0, 1).map((s) => s.use), ...base, outputs: chosen };
      if (verifyOn && info?.verify) Object.assign(out, { verify: verifier, accept, cost_per_check: Number(String(cost).replace(",", ".")) || 0 });
      return out;
    }
    const act = byUse[single];
    const mine = Object.fromEntries([...(act?.inputs || []), ...(act?.optional || [])]
      .map((i) => [i, inputs[i] || ""]).filter(([, v]) => String(v).trim()));
    return { type: "enrich", provider: act?.provider, action: act?.action, ...mine, ...base, outputs: chosen };
  };

  const shownInputs = waterfallJob ? allInputs : [...(singleAct?.inputs || []), ...(singleAct?.optional || [])];

  const logoOf = (v: string) => (v === "debounce" ? "DeBounce" : spec.providers[v]?.name || v);

  return (
    <>
      <BuilderHead kind={kindOfColumn("waterfall", { job })} title={existing ? label(existing.name) : info?.label || label(job)} onBack={onBack} onClose={onCancel}
        sub={existing ? (waterfallJob ? "Asks providers in order" : info?.doc || "Looks something up") : `Goes ${position > 0 ? `after ${label(spec.columns[position - 1].name)}` : "first"}`} />
      <div className="pbody">
        {!existing && <><Lbl>Column name</Lbl><TextBox label="Column name" value={colName} onChange={(v) => setColName(slug(v) || "")} /></>}

        <Section title="Uses" note={waterfallJob ? "Each provider takes what it needs" : undefined}>
          {shownInputs.length === 0 && <p className="hint">This provider needs nothing from your list.</p>}
          {shownInputs.map((i) => {
            const required = !waterfallJob && !!singleAct?.inputs.includes(i);
            const freeText = ["titles", "fallback_titles", "exclude_titles"].includes(i);
            const name = INPUT_LABEL[i] || label(i);
            return <div key={i} className={freeText ? "" : "pair"}><Lbl>{name}{required && <span className="req">needed</span>}</Lbl>
              {freeText ? <TextBox label={name} value={inputs[i] || ""} placeholder="Head of Sales, VP Sales" onChange={(v) => setInputs({ ...inputs, [i]: v })} />
                : <ColumnPick label={name} value={inputs[i] || ""} columns={columns} sample={sample} onChange={(v) => setInputs({ ...inputs, [i]: v })} />}</div>;
          })}
        </Section>

        <Section title={waterfallJob ? "Providers" : "Provider"} note={waterfallJob && chain ? `Stops at the first ${info?.verify && verifyOn ? "safe address" : "answer"}` : undefined}>
          {waterfallJob && <div className="line"><span>If one finds nothing, ask the next</span><Toggle label="If one finds nothing, ask the next" on={chain} onChange={setChain} /></div>}
          <div className="box">
            {waterfallJob ? steps.filter((s) => byUse[s.use]).map((s, i) => {
              const a = byUse[s.use];
              const active = s.on && (chain || onSteps.indexOf(s) === 0);
              return (
                <div key={s.use} className={cx("step drag", !active && "off", drag === i && "held")} draggable onDragStart={() => setDrag(i)} onDragEnd={() => setDrag(null)}
                  onDragOver={(e) => e.preventDefault()} onDrop={() => { if (drag !== null) move(drag, i); setDrag(null); }}>
                  <DotsSixVerticalIcon weight="bold" className="grab" /><Logo name={a.info.name} size={24} />
                  <span className="stepname" title={onHover(a)}>{a.info.name}{!a.tested && <small>Not tested</small>}</span>
                  <KeyTag set={a.info.key_set} envName={a.info.key_env} label={a.info.name} onSaved={reload} />
                  <span className="moves"><button type="button" aria-label={`Move ${a.info.name} up`} onClick={() => move(i, i - 1)}><CaretUpIcon weight="bold" /></button><button type="button" aria-label={`Move ${a.info.name} down`} onClick={() => move(i, i + 1)}><CaretDownIcon weight="bold" /></button></span>
                  <Toggle label={`Use ${a.info.name}`} on={s.on} onChange={(on) => setSteps(steps.map((x) => (x.use === s.use ? { ...x, on } : x)))} />
                </div>
              );
            }) : actions.map((a) => (
              <label key={a.use} className="step choose"><input type="radio" name="provider" checked={single === a.use} onChange={() => setSingle(a.use)} /><Logo name={a.info.name} size={24} />
                <span className="stepname" title={onHover(a)}>{a.info.name}{!a.tested && <small>Not tested</small>}</span>
                <KeyTag set={a.info.key_set} envName={a.info.key_env} label={a.info.name} onSaved={reload} /></label>
            ))}
          </div>
          {missingKeys.length > 0 && <div className="callout warn">Add a key for {missingKeys.join(" and ")}, or switch {missingKeys.length > 1 ? "them" : "it"} off.</div>}
        </Section>

        {waterfallJob && info?.verify && <Section title="Check each address">
          <div className="line"><span>Verify before keeping it</span><Toggle label="Verify before keeping it" on={verifyOn} onChange={setVerifyOn} /></div>
          {verifyOn && <>
            <div className="pair"><Lbl>Checked by</Lbl><Pick label="Checked by" value={verifier} onChange={(v) => { setVerifier(v); if (v === "debounce" && !cost) setCost("0.0015"); }}
              options={verifierNames.map((v) => ({ value: v, label: logoOf(v), icon: <Logo name={logoOf(v)} />, hint: keyed(v) ? undefined : "No key" }))} /></div>
            <div className="pair"><Lbl>Cost of one check</Lbl><TextBox label="Cost of one check, in dollars" inputMode="decimal" value={cost} placeholder="0.0015" onChange={setCost} /></div>
            <div className="pair"><Lbl>Keep</Lbl><Pick label="Which addresses to keep" value={accept} onChange={setAccept} options={[{ value: "safe", label: "Safe ones, risky as a fallback" }, { value: "safe_risky", label: "Safe and risky" }]} /></div>
          </>}
        </Section>}

        {fieldChoices.length > 0 && <Section title="Also show as columns" closed={!!existing}>
          <div className="tickgrid">{fieldChoices.map((f) => <Tick key={f} checked={outputs.has(f)} onChange={(on) => { const next = new Set(outputs); if (on) next.add(f); else next.delete(f); setOutputs(next); }}>
            {label(f)}<small>{({ found_by: "Which provider found it", tried: "Every step and its answer", check: "Safe, risky, or unknown", check_reason: "Why the verifier said so" } as Record<string, string>)[f] || ""}</small></Tick>)}</div>
          <p className="hint">The rest stays in each cell's details.</p>
        </Section>}

        <Section title="Runs when" closed={!onlyEmpty}>
          <Pick label="Runs when" value={onlyEmpty} onChange={setOnlyEmpty} options={[{ value: "", label: "Always" }, ...columns.map((c) => ({ value: c, label: `${label(c)} is empty` }))]} />
        </Section>
        <Problems problems={problems} />
      </div>
      <Footer spec={spec} chip={chipText()} saving={saving} disabled={!colName || (waterfallJob ? !used.length : !single) || missingKeys.length > 0} save={(run) => save(build(), run)} />
    </>
  );
}

// ---------------------------------------------------------------------------
// Verify email
// ---------------------------------------------------------------------------

export function VerifyEditor({ spec, name, index, sample, onSaved, onCancel, onBack, reload }: {
  spec: SpecData; name: string | null; index?: number; sample: Sample; onSaved: Saved; onCancel: () => void; onBack?: () => void; reload: () => void;
}) {
  const existing = spec.columns.find((c) => c.name === name);
  const config = existing?.config || {};
  const position = existing ? spec.columns.indexOf(existing) : Math.max(0, Math.min(index ?? spec.columns.length, spec.columns.length));
  const earlier = spec.columns.slice(0, position);
  const columns = [...spec.headers, ...earlier.map((c) => c.name)];
  // The email to check: an earlier email lookup if there is one, else an email header.
  const lastFind = [...earlier].reverse().find((c) => c.type === "waterfall" && String(c.config.job).includes("email"));
  const [colName, setColName] = useState(name || "email_check");
  const [email, setEmail] = useState(String(config.email || (lastFind ? `{{${lastFind.name}}}` : guessColumn("email", columns, sample) ? `{{${guessColumn("email", columns, sample)}}}` : "")));
  const verifiers = ["debounce", ...Object.entries(spec.providers || {}).filter(([, p]) => p.kinds.includes("verify")).map(([n]) => n)];
  const keyed = (v: string) => v === "debounce" ? spec.debounce_key_set : !!spec.providers?.[v]?.key_set;
  const [provider, setProvider] = useState(String(config.provider || verifiers.find(keyed) || "debounce"));
  const [cost, setCost] = useState(config.cost_per_check != null ? String(config.cost_per_check) : provider === "debounce" ? "0.0015" : "");
  const FIELDS = ["reason", "role", "free", "did_you_mean"];
  const [outputs, setOutputs] = useState<Set<string>>(() => new Set(Array.isArray(config.outputs) ? config.outputs as string[] : FIELDS));
  const { saving, problems, save } = useSave(spec, !!existing, existing ? existing.name : colName, position, onSaved);

  const build = () => {
    const keep = carried(config, ["email", "provider", "cost_per_check", "outputs"]);
    const out: Record<string, unknown> = { type: "verify", email, cost_per_check: Number(String(cost).replace(",", ".")) || 0, ...keep,
      outputs: FIELDS.filter((f) => outputs.has(f)) };
    if (provider !== "debounce") out.provider = provider;
    return out;
  };
  const nameOf = (v: string) => (v === "debounce" ? "DeBounce" : spec.providers[v]?.name || v);
  const tested = (v: string) => v === "debounce" || !!spec.providers[v]?.tested;

  return (
    <>
      <BuilderHead kind={kindOfColumn("verify")} title={existing ? label(existing.name) : "Verify email"} onBack={onBack} onClose={onCancel}
        sub={existing ? "Is each address safe to send to?" : `Goes ${position > 0 ? `after ${label(spec.columns[position - 1].name)}` : "first"}`} />
      <div className="pbody">
        {!existing && <><Lbl>Column name</Lbl><TextBox label="Column name" value={colName} onChange={(v) => setColName(slug(v) || "")} /></>}
        <Lbl>Email to check</Lbl>
        <ColumnPick label="Email to check" value={email} columns={columns} sample={sample} onChange={setEmail} placeholder="Choose a column" />
        <Section title="Verifier">
          <div className="box">{verifiers.map((v) => (
            <label key={v} className="step choose"><input type="radio" name="verifier" checked={provider === v} onChange={() => { setProvider(v); if (v === "debounce" && !cost) setCost("0.0015"); }} />
              <Logo name={nameOf(v)} size={24} /><span className="stepname">{nameOf(v)}{!tested(v) && <small>Not tested</small>}</span>
              <KeyTag set={keyed(v)} envName={v === "debounce" ? "DEBOUNCE_API_KEY" : spec.providers[v]?.key_env} label={nameOf(v)} onSaved={reload} /></label>))}</div>
          <div className="pair"><Lbl>Cost of one check</Lbl><TextBox label="Cost of one check, in dollars" inputMode="decimal" value={cost} placeholder="0.0015" onChange={setCost} /></div>
          <p className="hint">In dollars, so the run's cap counts it. Verifiers disagree with each other, so keep to one per list.</p>
        </Section>
        <Section title="What comes back">
          <div className="verdicts"><Tag tone="ok">Safe</Tag><span>Send</span><Tag tone="warn">Risky</Tag><span>The server accepts everything, so it is your call</span><Tag tone="no">Invalid</Tag><span>Leave it out</span><Tag tone="skip">Unknown</Tag><span>Asked again on the next run</span></div>
        </Section>
        <Section title="Also show as columns" closed={!!existing}>
          <div className="tickgrid">{FIELDS.map((f) => <Tick key={f} checked={outputs.has(f)} onChange={(on) => { const next = new Set(outputs); if (on) next.add(f); else next.delete(f); setOutputs(next); }}>
            {label(f)}<small>{({ reason: "Why the verifier said so", role: "info@ and sales@", free: "Gmail and the like", did_you_mean: "A suggested fix for a typo" } as Record<string, string>)[f]}</small></Tick>)}</div>
        </Section>
        {!keyed(provider) && <div className="callout warn">Add a key for {nameOf(provider)}, or pick another verifier.</div>}
        <Problems problems={problems} />
      </div>
      <Footer spec={spec} chip={cost ? `$${cost} a check` : "Set the cost of a check"} saving={saving} disabled={!colName || !email || !keyed(provider)} save={(run) => save(build(), run)} />
    </>
  );
}
