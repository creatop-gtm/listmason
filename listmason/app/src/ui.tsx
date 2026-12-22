// The pieces every screen is built from: Phosphor icons by what a column does, the
// providers' logos, and Kumo's controls set up the way this app uses them.

import { useMemo, useState, type ReactNode } from "react";
import { Button } from "@cloudflare/kumo/components/button";
import { Checkbox } from "@cloudflare/kumo/components/checkbox";
import { Dialog as KumoDialog } from "@cloudflare/kumo/components/dialog";
import { DropdownMenu } from "@cloudflare/kumo/components/dropdown";
import { Input, InputArea } from "@cloudflare/kumo/components/input";
import { Select } from "@cloudflare/kumo/components/select";
import { Switch } from "@cloudflare/kumo/components/switch";
import { createKumoToastManager } from "@cloudflare/kumo/components/toast";
import { linkOf } from "./lib";
import { Tooltip } from "@cloudflare/kumo/components/tooltip";
import {
  AtIcon, BracketsCurlyIcon, BuildingsIcon, CaretDownIcon, EraserIcon, GlobeIcon, HashIcon, IdentificationCardIcon, LinkedinLogoIcon, LinkIcon,
  PencilSimpleLineIcon, PhoneIcon, SealCheckIcon, ShieldCheckIcon, SparkleIcon, StarIcon, TextTIcon, UserCheckIcon, UserIcon, XIcon, type Icon,
} from "@phosphor-icons/react";

export { Button, DropdownMenu };
export const cx = (...names: (string | false | null | undefined)[]) => names.filter(Boolean).join(" ");

// ---------------------------------------------------------------------------
// Icons: what a column does
// ---------------------------------------------------------------------------

export type Tone = "list" | "read" | "ai" | "find" | "check" | "clean" | "api" | "review";
const BY_JOB: Record<string, Icon | undefined> = { work_email: AtIcon, personal_email: AtIcon, any_email: AtIcon, phone: PhoneIcon, linkedin_url: LinkedinLogoIcon,
  company_linkedin: LinkedinLogoIcon, best_contact: UserIcon, person: IdentificationCardIcon, company: BuildingsIcon };
const BY_TYPE: Record<string, [Icon, Tone]> = {
  fetch: [GlobeIcon, "read"], ai: [SparkleIcon, "ai"], enrich: [IdentificationCardIcon, "find"], waterfall: [AtIcon, "find"],
  verify: [SealCheckIcon, "check"], check: [ShieldCheckIcon, "check"], name_email: [UserCheckIcon, "check"], normalize: [EraserIcon, "clean"],
  http: [BracketsCurlyIcon, "api"], written: [PencilSimpleLineIcon, "ai"], input: [TextTIcon, "list"], review: [StarIcon, "review"],
};
/** The icon of a list column, from its heading. */
const listIcon = (header: string): Icon => {
  const h = header.toLowerCase();
  return /linkedin/.test(h) ? LinkedinLogoIcon : /mail/.test(h) ? AtIcon : /phone|mobile/.test(h) ? PhoneIcon : /website|domain|url/.test(h) ? LinkIcon
    : /company|account|organi/.test(h) ? BuildingsIcon : /name|contact/.test(h) ? UserIcon : /count|employees|size|revenue|number/.test(h) ? HashIcon : TextTIcon;
};
export function kindOfColumn(type: string, opts: { job?: string; action?: string; header?: string } = {}): [Icon, Tone] {
  if (type === "input") return [listIcon(opts.header || ""), "list"];
  const [icon, tone] = BY_TYPE[type] || BY_TYPE.input;
  const named = BY_JOB[opts.job || ""];
  const found = named ?? Object.entries(BY_JOB).find(([k]) => opts.action?.includes(k))?.[1];
  return [found && tone === "find" ? found : icon, tone];
}
export function kindOfStep(step: { type: string; config: Record<string, unknown> }) {
  return kindOfColumn(step.type, { job: String(step.config.job || ""), action: String(step.config.action || "") });
}

/** The coloured square: two-tone icon on a soft ground. */
export function Tile({ kind: [Glyph, tone], size = "md" }: { kind: [Icon, Tone]; size?: "sm" | "md" }) {
  return <span className={`tile ${tone} ${size}`}><Glyph weight="duotone" /></span>;
}

// ---------------------------------------------------------------------------
// Logos
// ---------------------------------------------------------------------------

const FILES = import.meta.glob("./logos/*", { eager: true, query: "?url", import: "default" }) as Record<string, string>;
const LOGOS = Object.fromEntries(Object.entries(FILES).map(([path, url]) => [path.replace(/^.*\/([^/.]+)\.\w+$/, "$1"), url]));
const HUES = ["#3657d6", "#8a3fd1", "#2c9a5b", "#c4540a", "#0c7577", "#b52d66"];
const hueOf = (text: string) => [...text].reduce((n, c) => (n * 31 + c.charCodeAt(0)) >>> 0, 7);

/** A provider's own logo; a provider somebody added gets its first letter. */
export function Logo({ name, size = 16 }: { name: string; size?: number }) {
  const key = name.toLowerCase().replace(/[:.(\s].*$/, (m) => (/^\s/.test(m) ? m : "")).replace(/[^a-z0-9]/g, "");
  const url = LOGOS[key];
  const box = { width: size, height: size, borderRadius: Math.max(4, size / 4) };
  if (url) return <img className="logo" src={url} alt={name} title={name} style={box} />;
  return <span className="logo letter" title={name} style={{ ...box, background: HUES[hueOf(key) % HUES.length], fontSize: size * 0.6 }}>{name.charAt(0).toUpperCase()}</span>;
}

/** A company's square: its first letter, always in the same colour. Nothing is fetched. */
export function Letter({ name }: { name: string }) {
  return <span className={`letter-tile c${hueOf(name) % 6}`}>{(name.match(/[a-z0-9]/i)?.[0] || "?").toUpperCase()}</span>;
}

// ---------------------------------------------------------------------------
// Controls
// ---------------------------------------------------------------------------

export function Tag({ tone, icon, children, title }: { tone: "ok" | "no" | "warn" | "skip" | "plain"; icon?: ReactNode; children: ReactNode; title?: string }) {
  return <span className={`tag ${tone}`} title={title}>{icon}{children}</span>;
}

/** A web address, opened in a new tab. Anything else is shown as the text it is. */
export function Linked({ text, column, children, className }: { text: string; column?: string; children?: ReactNode; className?: string }) {
  const to = linkOf(text, column);
  if (!to) return className ? <span className={className}>{children ?? text}</span> : <>{children ?? text}</>;
  return (
    <a className={cx("link", className)} href={to} target="_blank" rel="noopener noreferrer" title={`Open ${to}`} tabIndex={-1} draggable={false}
      onClick={(e) => {
        const cell = e.currentTarget.closest<HTMLElement>('[role="gridcell"]');
        if (!cell) return;
        // Shift and a click picks cells, and so does a drag that ends where it began. Only a plain click follows the link.
        if (e.shiftKey || cell.closest("[data-picking]")) { e.preventDefault(); return; }
        e.stopPropagation(); // the details stay as they are
        cell.focus({ preventScroll: true }); // and the keys stay with the table
      }}>{children ?? text}</a>
  );
}

export function IconButton({ icon: Glyph, label, onClick, disabled, className }: { icon: Icon; label: string; onClick?: () => void; disabled?: boolean; className?: string }) {
  return (
    <Tooltip content={label} render={<Button variant="ghost" size="sm" shape="square" aria-label={label} className={className} disabled={disabled} onClick={onClick}><Glyph /></Button>} />
  );
}

export type Option = { value: string; label: string; icon?: ReactNode; hint?: string; group?: string };
const NONE = "\u0000none";

/** A list to pick one thing from. An empty value is a choice of its own when an option has it. */
export function Pick({ value, options, onChange, placeholder, label, disabled, className }: {
  value: string; options: Option[]; onChange: (value: string) => void; placeholder?: string; label: string; disabled?: boolean; className?: string;
}) {
  const groups = useMemo(() => {
    const out: [string, Option[]][] = [];
    for (const o of options) { const g = o.group || ""; const last = out.find(([n]) => n === g); if (last) last[1].push(o); else out.push([g, [o]]); }
    return out;
  }, [options]);
  const show = (o: Option) => <span className="optrow">{o.icon}<span className="opttext">{o.label}</span>{o.hint && <span className="opthint">{o.hint}</span>}</span>;
  const known = options.find((o) => o.value === value);
  return (
    <Select aria-label={label} size="sm" className={cx("pickbox", className)} disabled={disabled} placeholder={placeholder}
      value={known ? value || NONE : null} onValueChange={(v) => onChange(!v || v === NONE ? "" : String(v))}
      renderValue={() => (known ? show(known) : <span className="opthint">{placeholder || "Choose"}</span>)}>
      {groups.map(([name, list]) => name
        ? <Select.Group key={name}><Select.GroupLabel>{name}</Select.GroupLabel>{list.map((o) => <Select.Option key={o.value || NONE} value={o.value || NONE}>{show(o)}</Select.Option>)}</Select.Group>
        : list.map((o) => <Select.Option key={o.value || NONE} value={o.value || NONE}>{show(o)}</Select.Option>))}
    </Select>
  );
}

export function TextBox(props: { value: string; onChange: (v: string) => void; label: string; placeholder?: string; type?: string; autoFocus?: boolean;
  className?: string; inputMode?: "decimal"; onEnter?: () => void; onEscape?: () => void }) {
  const { value, onChange, label, onEnter, onEscape, className, ...rest } = props;
  return <Input size="sm" aria-label={label} className={cx("textbox", className)} value={value} {...rest} onChange={(e) => onChange(e.target.value)}
    onKeyDown={(e) => { if (e.key === "Enter") onEnter?.(); if (e.key === "Escape") onEscape?.(); }} />;
}

export function TextArea({ value, onChange, label, rows = 4, placeholder, onBlur, code }: { value: string; onChange: (v: string) => void; label: string;
  rows?: number; placeholder?: string; onBlur?: () => void; code?: boolean }) {
  return <InputArea aria-label={label} className={cx("textarea", code && "code")} rows={rows} value={value} placeholder={placeholder} onBlur={onBlur} onChange={(e) => onChange(e.target.value)} />;
}

export function Tick({ checked, onChange, children, disabled }: { checked: boolean; onChange?: (on: boolean) => void; children: ReactNode; disabled?: boolean }) {
  return <Checkbox className="tick" label={<span className="ticktext">{children}</span>} checked={checked} disabled={disabled} onCheckedChange={(on) => onChange?.(!!on)} />;
}

export function Toggle({ on, onChange, label }: { on: boolean; onChange: (on: boolean) => void; label: string }) {
  return <Switch size="sm" aria-label={label} checked={on} onCheckedChange={(v) => onChange(!!v)} />;
}

/** A titled part of a panel that folds. */
export function Section({ title, note, children, closed }: { title: string; note?: ReactNode; children: ReactNode; closed?: boolean }) {
  const [open, setOpen] = useState(!closed);
  return (
    <section className="sec">
      <button type="button" className="sechead" aria-expanded={open} onClick={() => setOpen(!open)}><b>{title}</b>{note && <span>{note}</span>}<CaretDownIcon weight="bold" className={open ? "" : "shut"} /></button>
      {open && <div className="secbody">{children}</div>}
    </section>
  );
}

export function Lbl({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  return <div className="lbl"><span>{children}</span>{aside}</div>;
}

export function PanelHead({ kind, title, sub, children }: { kind: [Icon, Tone]; title: ReactNode; sub?: ReactNode; children?: ReactNode }) {
  return <div className="phead"><Tile kind={kind} /><div className="ptitle"><h2>{title}</h2>{sub && <p>{sub}</p>}</div>{children}</div>;
}

/** Text with its {{column}} parts picked out. */
export function Template({ text }: { text: string }) {
  return <>{text.split(/(\{\{[^}]+\}\})/g).map((part, i) => (part.startsWith("{{") ? <span key={i} className="tok">{part.slice(2, -2).trim()}</span> : part))}</>;
}

// ---------------------------------------------------------------------------
// Windows, messages, and questions
// ---------------------------------------------------------------------------

export function Dialog({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  return (
    <KumoDialog.Root open onOpenChange={(open) => { if (!open) onClose(); }}>
      <KumoDialog className={cx("dlg", wide && "wide")}>
        <div className="dhead"><KumoDialog.Title className="dtitle">{title}</KumoDialog.Title>
          <Button variant="ghost" size="sm" shape="square" aria-label="Close" onClick={onClose}><XIcon /></Button></div>
        <div className="dbody">{children}</div>
      </KumoDialog>
    </KumoDialog.Root>
  );
}

export const toasts = createKumoToastManager();
export const say = (title: string, bad = false) => toasts.add({ title, variant: bad ? "error" : "default", timeout: bad ? 9000 : 2600 });

export type Question = { title: string; body: ReactNode; yes: string; danger?: boolean; ask?: string; answer: (value: string | null) => void };

/** A yes or no, or one line of text, asked in the app's own window. */
export function Ask({ question, done }: { question: Question; done: () => void }) {
  const [text, setText] = useState(question.ask ?? "");
  const answer = (value: string | null) => { question.answer(value); done(); };
  const yes = () => { if (question.ask === undefined || text.trim()) answer(text.trim()); };
  return (
    <Dialog title={question.title} onClose={() => answer(null)}>
      <p>{question.body}</p>
      {question.ask !== undefined && <TextBox autoFocus label={question.title} value={text} onChange={setText} onEnter={yes} />}
      <div className="dfoot"><Button size="sm" onClick={() => answer(null)}>Cancel</Button>
        <Button size="sm" autoFocus={question.ask === undefined} variant={question.danger ? "destructive" : "primary"} onClick={yes}>{question.yes}</Button></div>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// The menu that opens where you click
// ---------------------------------------------------------------------------

export type MenuItem = { label: string; icon?: Icon; onClick?: () => void; disabled?: boolean; hint?: string; danger?: boolean; checked?: boolean; keep?: boolean; /** The key that does the same. */ keys?: string; /** Opens these beside it. */ items?: MenuItem[] } | "divider";
/** `title` is shown above the items; `name` is only read aloud, where what the menu is for is plain to see. */
export type MenuState = { x: number; y: number; title?: string; name?: string; items: MenuItem[] };

export function MenuItems({ items }: { items: MenuItem[] }) {
  return <>{items.map((item, i) => item === "divider" ? <DropdownMenu.Separator key={i} /> : item.items ? (
    <DropdownMenu.Sub key={i}><DropdownMenu.SubTrigger icon={item.icon}>{item.label}</DropdownMenu.SubTrigger><DropdownMenu.SubContent className="menu"><MenuItems items={item.items} /></DropdownMenu.SubContent></DropdownMenu.Sub>
  ) : (
    <DropdownMenu.Item key={i} icon={item.icon} inset={!item.icon} variant={item.danger ? "danger" : "default"} disabled={item.disabled} selected={item.checked}
      closeOnClick={!item.keep} onClick={() => item.onClick?.()}>
      <span title={item.hint}>{item.label}</span>{item.keys && <kbd aria-hidden="true">{item.keys}</kbd>}
    </DropdownMenu.Item>
  ))}</>;
}

export function PointMenu({ menu, close }: { menu: MenuState; close: () => void }) {
  const anchor = useMemo(() => ({ getBoundingClientRect: () => DOMRect.fromRect({ x: menu.x, y: menu.y, width: 0, height: 0 }) }), [menu]);
  return (
    <DropdownMenu open onOpenChange={(open) => { if (!open) close(); }}>
      <DropdownMenu.Portal>
        <DropdownMenu.Positioner anchor={anchor} align="start" sideOffset={2}>
          <DropdownMenu.Popup className="menu" aria-label={menu.name} onContextMenu={(e) => e.preventDefault()}>
            <DropdownMenu.Group>{menu.title && <DropdownMenu.Label>{menu.title}</DropdownMenu.Label>}<MenuItems items={menu.items} /></DropdownMenu.Group>
          </DropdownMenu.Popup>
        </DropdownMenu.Positioner>
      </DropdownMenu.Portal>
    </DropdownMenu>
  );
}

export const toneFor = (verdict: "pass" | "close" | "fail" | null) => (verdict === "pass" ? "ok" : verdict === "fail" ? "no" : verdict === "close" ? "warn" : "skip");
