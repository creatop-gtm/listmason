import { useEffect, useMemo, useState } from "react";
import { ArrowLeftIcon, PlusIcon, TrashIcon, XIcon } from "@phosphor-icons/react";
import { changeColumn, type ProviderInfo, type SpecColumn, type SpecData } from "./api";
import { Problems } from "./ColumnBuilder";
import { label } from "./lib";
import { Button, IconButton, kindOfColumn, Lbl, Logo, PanelHead, Pick, Template, TextArea, TextBox, Toggle } from "./ui";

// Settings every column type takes, beside its own.
const COMMON = ["skip_if_empty", "skip_if_filled", "only_if", "keep", "workers", "cache", "cache_days"];
const LONG_TEXT = new Set(["prompt", "system", "text", "body", "url"]);
const PROVIDERS = ["anthropic", "openai"];
const EFFORT: Record<string, string[]> = { anthropic: ["low", "medium", "high", "xhigh", "max"], openai: ["minimal", "low", "medium", "high"] };
const family = (model: string) => (model.startsWith("claude") ? "Anthropic" : /^(gpt|o\d)/.test(model) ? "OpenAI" : "Other");

const WHAT: Record<string, string> = {
  ai: "One prompt for each row",
  fetch: "Reads a page's main text",
  http: "One request for each row",
  check: "Your rules, on text another column wrote",
  verify: "Is the address safe to send to",
  enrich: "One lookup for each row",
  waterfall: "Asks providers in order",
  normalize: "Writes the name as a person would",
  name_email: "Does the email belong to the person named",
  written: "Text written outside a run",
};
const TITLE: Record<string, string> = { ai: "AI prompt", fetch: "Read a website", http: "Call an API", check: "Check copy", verify: "Verify email", enrich: "Any provider lookup",
  waterfall: "Waterfall", normalize: "Clean company name", name_email: "Name matches the email", written: "Written text" };
const KEY_NAME: Record<string, string> = { system: "Instructions", prompt: "Prompt for each row", max_tokens: "Longest answer, in tokens", skip_if_empty: "Skip when empty", skip_if_filled: "Skip when filled", url: "Page or address" };
const keyName = (key: string) => KEY_NAME[key] || label(key);

/** The setting names a type's documentation lists, in its order. */
function keysFromDoc(doc: string): string[] {
  return doc.split("\n").map((l) => l.match(/^([a-z_]+)\s{2,}/)?.[1]).filter((k): k is string => !!k && k !== "outputs");
}

// List headers an action's input is usually found under, most likely first.
const INPUT_HEADERS: Record<string, string[]> = {
  domain: ["website", "domain", "company_website", "company_domain", "company website", "company domain", "url"],
  linkedin_url: ["linkedin_url", "linkedin", "person_linkedin_url", "linkedin url", "profile_url", "person linkedin url"],
  company_linkedin_url: ["company_linkedin_url", "company_linkedin", "company linkedin url", "company linkedin"],
  email: ["email", "work_email", "email address"],
  first_name: ["first_name", "first name", "firstname"],
  last_name: ["last_name", "last name", "lastname"],
  full_name: ["name", "full_name", "full name"],
  company: ["company", "company_name", "company name", "organization"],
  company_name: ["company_name", "company", "company name"],
  website: ["website", "domain", "company_website", "company website"],
  job_title: ["title", "job_title", "job title"],
};

/** A template for an action's input from the list's headers, or "" when none fits. */
function guessInput(input: string, spec: SpecData): string {
  const wanted = INPUT_HEADERS[input] || [input];
  const found = wanted.map((w) => spec.headers.find((h) => h.toLowerCase() === w)).find(Boolean);
  return found ? `{{${found}}}` : "";
}

/** The settings an enrich column starts from for one provider's action. */
function enrichConfig(spec: SpecData, provider: string, action?: string): Record<string, unknown> {
  const info: ProviderInfo | undefined = spec.providers?.[provider];
  if (!info) return { provider, action: action || "" };
  const name = action && info.actions[action] ? action : Object.keys(info.actions)[0];
  const act = info.actions[name];
  const out: Record<string, unknown> = { provider, action: name };
  for (const input of act.inputs) out[input] = guessInput(input, spec);
  for (const input of act.optional) { const g = guessInput(input, spec); if (g) out[input] = g; }
  return out;
}

// Data providers, Apollo first, as the one most people have, then by name.
const dataProviders = (spec: SpecData) => Object.entries(spec.providers || {}).filter(([, p]) => p.kinds.includes("data"))
  .sort(([a], [b]) => (a === "apollo" ? -1 : b === "apollo" ? 1 : a.localeCompare(b)));
const verifiers = (spec: SpecData) => ["debounce", ...Object.entries(spec.providers || {}).filter(([, p]) => p.kinds.includes("verify")).map(([n]) => n)];

function defaults(type: string, spec: SpecData, before: string | null): Record<string, unknown> {
  const header = (...names: string[]) => spec.headers.find((h) => names.includes(h.toLowerCase())) || names[0];
  switch (type) {
    case "ai": return { model: "claude-haiku-5-5", max_tokens: 300, prompt: before ? `{{${before}}}` : "" };
    case "fetch": return { url: `{{${header("company_website", "website", "company_domain", "domain")}}}`, max_chars: 3000 };
    case "http": return { url: "" };
    case "check": return { text: before ? `{{${before}}}` : "", max_words: 35, max_sentences: 1 };
    case "verify": return { email: `{{${header("email")}}}`, cost_per_check: 0.0015 };
    case "enrich": { const first = dataProviders(spec)[0]; return first ? enrichConfig(spec, first[0]) : {}; }
    case "normalize": return { text: `{{${header("company", "company name", "company_name")}}}` };
    default: return {};
  }
}

// How a value is shown in a box, and read back.
function show(value: unknown): string {
  if (Array.isArray(value)) return value.map((v) => String(v)).join("\n");
  if (value && typeof value === "object") return Object.entries(value as Record<string, unknown>).map(([k, v]) => `${k} = ${v}`).join("\n");
  return value == null ? "" : String(value);
}

function read(text: string, like: unknown): unknown {
  if (Array.isArray(like)) return text.split("\n").map((s) => s.trim()).filter(Boolean);
  if (like && typeof like === "object") {
    const out: Record<string, string> = {};
    for (const line of text.split("\n")) {
      const at = line.indexOf("=");
      if (at > 0) out[line.slice(0, at).trim()] = line.slice(at + 1).trim();
    }
    return out;
  }
  if (typeof like === "number") return text.trim() === "" ? null : Number(text);
  if (typeof like === "boolean") return text === "true";
  return text;
}

function guess(text: string): unknown {
  const t = text.trim();
  if (t === "true" || t === "false") return t === "true";
  if (t !== "" && !Number.isNaN(Number(t))) return Number(t);
  if (t.startsWith("[")) { try { return JSON.parse(t); } catch { /* text it is */ } }
  return text;
}

export function ColumnEditor(props: {
  spec: SpecData;
  name: string | null;          // null: a new column
  index?: number;               // where a new column goes
  presetType?: string;
  onSaved: (run: boolean) => void;
  onCancel: () => void;
  onBack?: () => void;
}) {
  const { spec, name, index, presetType, onSaved, onCancel, onBack } = props;
  const existing: SpecColumn | undefined = spec.columns.find((c) => c.name === name);
  const position = existing ? spec.columns.indexOf(existing) : Math.max(0, Math.min(index ?? spec.columns.length, spec.columns.length));
  const before = position > 0 ? spec.columns[position - 1].name : null;

  const [type, setType] = useState(existing?.type || presetType || "");
  const [newName, setNewName] = useState(() => { const base = ({ ai: "research", fetch: "site", http: "api", check: "copy_check", normalize: "company_clean", name_email: "name_check", enrich: "lookup" } as Record<string, string>)[presetType || ""] || ""; let n = base, i = 2; while (base && spec.columns.some((c) => c.name === n)) n = `${base}_${i++}`; return n; });
  const [config, setConfig] = useState<Record<string, unknown>>(existing ? { ...existing.config } : presetType ? defaults(presetType, spec, before) : {});
  const [texts, setTexts] = useState<Record<string, string>>(() => Object.fromEntries(Object.entries(existing?.config || {}).map(([k, v]) => [k, show(v)])));
  const [fileTexts, setFileTexts] = useState<Record<string, string>>(() => Object.fromEntries(Object.entries(existing?.files || {}).map(([k, f]) => [k, f.text])));
  const [addKey, setAddKey] = useState("");
  const [addValue, setAddValue] = useState("");
  const [saving, setSaving] = useState(false);
  const [sure, setSure] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);

  // Starting a new column from a type fills in sensible first settings.
  useEffect(() => {
    if (existing || !type) return;
    const fresh = defaults(type, spec, before);
    setConfig(fresh);
    setTexts(Object.fromEntries(Object.entries(fresh).map(([k, v]) => [k, show(v)])));
  }, [type]); // eslint-disable-line react-hooks/exhaustive-deps

  const doc = spec.types[type] || "";
  const enrichAction = type === "enrich" ? spec.providers?.[String(config.provider)]?.actions[String(config.action)] : undefined;
  const known = useMemo(() => [...(enrichAction ? [...enrichAction.inputs, ...enrichAction.optional] : []),
    ...keysFromDoc(doc).filter((k) => !k.startsWith("<")), ...COMMON], [doc, enrichAction]);
  const missing = known.filter((k) => !(k in config));
  const earlier = spec.columns.slice(0, position).map((c) => c.name);

  const setText = (key: string, text: string) => setTexts((t) => ({ ...t, [key]: text }));
  const provider = String(texts.provider ?? config.provider ?? "anthropic");

  // Picking a model from another provider sets the provider to match, and drops
  // the settings only the other provider takes.
  const pickModel = (model: string) => {
    const openai = family(model) === "OpenAI";
    setText("model", model);
    if (openai) {
      setConfig((c) => { const next: Record<string, unknown> = { ...c, provider: "openai" }; delete next.thinking; return next; });
      setTexts((t) => { const next: Record<string, string> = { ...t, provider: "openai" }; delete next.thinking; return next; });
    } else if (family(model) === "Anthropic") {
      setConfig((c) => { const next = { ...c }; delete next.provider; delete next.base_url; return next; });
      setTexts((t) => { const next = { ...t }; delete next.provider; delete next.base_url; return next; });
    }
  };
  // A new provider or action replaces the inputs, keeping the settings every column takes.
  const pickEnrich = (providerName: string, action?: string) => {
    const keep = Object.fromEntries(Object.entries(config).filter(([k]) => COMMON.includes(k) || k === "key" || k === "cost_per_hit"));
    const fresh = { ...enrichConfig(spec, providerName, action), ...keep };
    setConfig(fresh);
    setTexts(Object.fromEntries(Object.entries(fresh).map(([k, v]) => [k, show(v)])));
  };
  const remove = (key: string) => {
    setConfig((c) => { const next = { ...c }; delete next[key]; return next; });
    setTexts((t) => { const next = { ...t }; delete next[key]; return next; });
  };
  const add = () => {
    const key = addKey.trim();
    if (!key || key in config) return;
    const value = key === "skip_if_empty" || key === "skip_if_filled" ? addValue.split(/[\n,]/).map((s) => s.trim()).filter(Boolean) : guess(addValue);
    setConfig((c) => ({ ...c, [key]: value }));
    setTexts((t) => ({ ...t, [key]: show(value) }));
    setAddKey(""); setAddValue("");
  };

  const build = (): Record<string, unknown> => {
    const out: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(config)) {
      if (existing?.files[key]) { out[key] = value; continue; }   // the include stays; its file changes
      const text = texts[key] ?? show(value);
      const typed = read(text, value);
      if (typed !== null && typed !== "") out[key] = typed;
    }
    return out;
  };

  const save = async (andRun: boolean) => {
    setSaving(true); setProblems([]);
    try {
      const files: Record<string, string> = {};
      for (const [key, f] of Object.entries(existing?.files || {})) if (fileTexts[key] !== f.text) files[f.path] = fileTexts[key];
      if (existing) {
        await changeColumn(spec.table, { op: "update", name: existing.name, column: { type, ...build() }, files });
      } else {
        await changeColumn(spec.table, { op: "insert", index: position, column: { name: newName.trim(), type, ...build() } });
      }
      onSaved(andRun);
    } catch (e) {
      const err = e as Error & { problems?: string[] };
      setProblems(err.problems?.length ? err.problems : [err.message]);
    } finally {
      setSaving(false);
    }
  };

  const removeColumn = async () => {
    if (!existing) return;
    if (!sure) { setSure(true); return; }
    setSaving(true); setProblems([]);
    try {
      await changeColumn(spec.table, { op: "delete", name: existing.name });
      onSaved(false);
    } catch (e) {
      const err = e as Error & { problems?: string[] };
      setProblems(err.problems?.length ? err.problems : [err.message]);
    } finally {
      setSaving(false);
    }
  };

  const control = (key: string, value: unknown) => {
    const name = keyName(key);
    const file = existing?.files[key];
    if (file) return <><p className="hint">From the file {file.path}, {(fileTexts[key] || "").split(/\s+/).filter(Boolean).length.toLocaleString()} words</p>
      <TextArea label={name} rows={12} value={fileTexts[key] ?? ""} onChange={(v) => setFileTexts((f) => ({ ...f, [key]: v }))} /></>;
    const text = texts[key] ?? show(value);
    const from = (list: string[], named: (v: string) => string = (v) => v, logo?: (v: string) => string) => (list.includes(text) || !text ? list : [text, ...list]).map((v) => ({ value: v, label: named(v), icon: logo ? <Logo name={logo(v)} /> : undefined }));
    if (key === "model") {
      const models = spec.models.includes(text) ? spec.models : [text, ...spec.models];
      return <><Pick label={name} value={text} onChange={pickModel} options={["Anthropic", "OpenAI", "Other"].flatMap((g) => models.filter((m) => family(m) === g).map((m) => ({ value: m, label: m, group: g, icon: <Logo name={g === "Other" ? m : g} /> })))} />
        <p className="hint">Every model here has a price, so its cost shows on each cell. For OpenRouter or a model on your own machine, set the provider to openai and add a base url.</p></>;
    }
    if (key === "provider" && type === "enrich") {
      const list = dataProviders(spec), info = spec.providers?.[text];
      return <><Pick label={name} value={text} onChange={(v) => pickEnrich(v)} options={from(list.map(([n]) => n), (n) => `${spec.providers?.[n]?.name || n}${spec.providers?.[n] && !spec.providers[n].tested ? ", not tested" : ""}`, (n) => spec.providers?.[n]?.name || n)} />
        {info && <p className="hint">{info.key_set ? "" : `Needs a key: ${info.key_env}. `}{info.billing}</p>}</>;
    }
    if (key === "action" && type === "enrich") {
      const info = spec.providers?.[String(texts.provider ?? config.provider)], act = info?.actions[text];
      return <><Pick label={name} value={text} onChange={(v) => pickEnrich(String(texts.provider ?? config.provider), v)} options={from(info ? Object.keys(info.actions) : [], label)} />
        {act && <p className="hint">{act.doc}</p>}</>;
    }
    if (key === "provider" && type === "verify") return <Pick label={name} value={text} onChange={(v) => setText(key, v)} options={from(verifiers(spec), (m) => (m === "debounce" ? "DeBounce" : spec.providers?.[m]?.name || m), (m) => m)} />;
    if (key === "provider") return <Pick label={name} value={text} onChange={(v) => setText(key, v)} options={from(PROVIDERS, label, (m) => m)} />;
    if (key === "effort") return <Pick label={name} value={text} onChange={(v) => setText(key, v)} options={from(EFFORT[provider] || EFFORT.anthropic, label)} />;
    if (typeof value === "boolean") return <div className="line"><span>{text === "true" ? "On" : "Off"}</span><Toggle label={name} on={text === "true"} onChange={(on) => setText(key, String(on))} /></div>;
    if (typeof value === "number") return <TextBox label={name} type="number" value={text} onChange={(v) => setText(key, v)} />;
    if (Array.isArray(value) || (value && typeof value === "object")) return <TextArea label={name} rows={Math.min(8, Math.max(2, text.split("\n").length))} value={text} onChange={(v) => setText(key, v)} placeholder={Array.isArray(value) ? "One on each line" : "name = value, one on each line"} />;
    if ((LONG_TEXT.has(key) && key !== "url") || text.length > 60 || text.includes("\n")) return <TextArea label={name} rows={Math.min(14, Math.max(4, Math.ceil(text.length / 46)))} value={text} onChange={(v) => setText(key, v)} />;
    return <TextBox label={name} value={text} onChange={(v) => setText(key, v)} />;
  };

  const readable = [...spec.headers, ...earlier];
  const ready = !!type && (!!existing || !!newName.trim());
  const [active, setActive] = useState("prompt");
  const insert = (column: string) => { if (active in config) setText(active, `${texts[active] ?? ""}${(texts[active] ?? "").match(/\S$/) ? " " : ""}{{${column}}}`); };
  const takesText = Object.entries(config).filter(([k, v]) => typeof v === "string" && LONG_TEXT.has(k) && !existing?.files[k]).map(([k]) => k);

  return (
    <>
      {onBack && <button type="button" className="backline" onClick={onBack}><ArrowLeftIcon />All functions</button>}
      <PanelHead kind={kindOfColumn(type || "input")} title={existing ? label(existing.name) : TITLE[type] || "New column"} sub={existing ? WHAT[type] || type : `Goes ${before ? `after ${label(before)}` : "first"}`}><IconButton icon={XIcon} label="Close" onClick={onCancel} /></PanelHead>
      <div className="pbody">
        {!existing && <>
          {!presetType && <><Lbl>What it does</Lbl><Pick label="What it does" value={type} placeholder="Choose" onChange={setType} options={Object.keys(spec.types).map((k) => ({ value: k, label: TITLE[k] || k }))} /></>}
          <Lbl>Column name</Lbl>
          <TextBox label="Column name" value={newName} placeholder="lowercase_with_underscores" onChange={(v) => setNewName(v.toLowerCase().replace(/[^a-z0-9_]/g, "_"))} />
        </>}

        {type && Object.entries(config).map(([key, value]) => (
          <div key={key} className="setting" onFocus={() => setActive(key)}>
            <Lbl aside={!existing?.files[key] && <button type="button" className="drop-setting" title={`Remove ${keyName(key).toLowerCase()}`} aria-label={`Remove ${keyName(key).toLowerCase()}`} onClick={() => remove(key)}><XIcon /></button>}>{keyName(key)}</Lbl>
            {control(key, value)}
            {takesText.includes(key) && key === (takesText.includes(active) ? active : takesText[0]) && readable.length > 0 && <div className="inserts"><span>Add a column</span>{readable.slice(0, 14).map((c) => <button type="button" key={c} onClick={() => { setActive(key); insert(c); }}>{label(c)}</button>)}</div>}
            {key === "batch" && <p className="hint">On, a full run sends this column to Anthropic's batch service at half the price and waits for it, usually under an hour.</p>}
            {(key === "skip_if_empty" || key === "skip_if_filled") && <p className="hint">Column names, one on each line. Earlier ones: {earlier.join(", ") || "none"}.</p>}
          </div>
        ))}

        {type && <>
          <Lbl>Add a setting</Lbl>
          <div className="addset">
            <Pick label="Setting" value={addKey} placeholder="Choose" onChange={setAddKey} options={missing.map((k) => ({ value: k, label: keyName(k) }))} />
            <TextBox label="Its value" value={addValue} placeholder="Value" onChange={setAddValue} onEnter={add} />
            <Button size="sm" shape="square" aria-label="Add the setting" onClick={add} disabled={!addKey}><PlusIcon /></Button>
          </div>
          <details className="doc"><summary>What each setting does</summary><pre><Template text={doc} /></pre></details>
        </>}
        <Problems problems={problems} />
        {existing && <Button size="sm" variant="secondary-destructive" className="gap" icon={TrashIcon} disabled={saving} onClick={removeColumn}>{sure ? "Yes, delete it" : "Delete column"}</Button>}
      </div>
      <div className="pfoot"><span className="sp" />
        <Button size="sm" disabled={saving || !ready} onClick={() => save(false)}>Save</Button>
        <Button size="sm" variant="primary" disabled={!ready} loading={saving} onClick={() => save(true)}>Save and run a sample</Button></div>
    </>
  );
}
