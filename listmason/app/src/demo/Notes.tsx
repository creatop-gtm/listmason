// Short notes with arrows in the free space under the demo's table, and a button to run it. They are measured from the
// table on the screen, so they follow its columns. Where the rows leave no space, they lie over the last few, until somebody scrolls or hides them.
import { useEffect, useState } from "react";
import { PlayIcon } from "@phosphor-icons/react";
import { Button } from "../ui";

type Point = [number, number];
interface Note { key: string; text: string; x: number; y: number; w: number; arrow: { from: Point; bend: Point; via?: Point; to: Point } }
interface Layout { top: number; left: number; width: number; height: number; covers: boolean; rows: number; run: Point; notes: Note[] }

const TALL = 196; // what the notes need
const one = (selector: string, from: ParentNode = document) => from.querySelector<HTMLElement>(selector);
const appButton = () => [...document.querySelectorAll<HTMLButtonElement>(".app button")].find((b) => b.textContent?.trim() === "Run all rows" && !b.closest(".notes"));

function measure(): Layout | null {
  const grid = one(".app .grid");
  if (!grid || one(".app .live") || innerHeight < 640) return null;
  const box = grid.getBoundingClientRect();
  if (box.width < 1080) return null;
  const rows = [...grid.querySelectorAll<HTMLElement>(".rdg-row:not(.rdg-summary-row)")].map((el) => ({ el, bottom: el.getBoundingClientRect().bottom }));
  if (!rows.length) return null;
  const totals = one(".rdg-summary-row > *", grid)?.getBoundingClientRect();
  const bottom = totals?.top ?? box.top + grid.clientHeight;
  const last = Math.max(...rows.map((r) => r.bottom));
  const covers = bottom - last < TALL - 30;
  if (covers && grid.scrollTop > 4) return null;
  // Over the rows, they start where a row ends, so nothing is cut in half.
  const top = covers ? Math.max(...rows.map((r) => r.bottom).filter((b) => b <= bottom - TALL + 8)) : last;
  if (!Number.isFinite(top)) return null;

  const heads = [...grid.querySelectorAll<HTMLElement>("[role=columnheader]")];
  const col = (name: string) => heads.find((h) => h.textContent!.trim().startsWith(name))?.getBoundingClientRect();
  const company = col("Company"), contact = col("Contact"), email = col("Work email"), research = col("Research");
  const right = Math.max(box.right - 250, Math.min(box.right - 200, (research?.right ?? 0) + 28));
  const notes: Note[] = [];
  if (company) notes.push({ key: "open", text: "Click any cell to see how it was filled", x: company.left + 14, y: top + 54, w: 150,
    arrow: { from: [company.left + 168, top + 66], bend: [company.left + 204, top + 34], to: [company.left + 160, top + 8] } });
  if (contact && totals) notes.push({ key: "plan", text: "Costs nothing extra: it runs on your own plan with the provider", x: contact.left + 12, y: bottom - 104, w: 164,
    arrow: { from: [contact.left + 184, bottom - 72], bend: [contact.left + 196, bottom - 22], to: [contact.left + 104, bottom - 10] } });
  // Only when the row right above has one: an arrow further up would run over the text.
  const skipped = research && rows.filter((r) => Math.abs(r.bottom - top) < 2)
    .flatMap((r) => [...r.el.querySelectorAll<HTMLElement>("[role=gridcell]")]).find((c) => c.textContent!.trim() === "Skipped" && Math.abs(c.getBoundingClientRect().left - research.left) < 2)?.getBoundingClientRect();
  if (email && research && skipped) notes.push({ key: "skipped", text: "Skipped: not a good fit, so nothing is spent on it", x: email.left + 12, y: top + 50, w: 178,
    arrow: { from: [email.left + 196, top + 58], bend: [research.left - 2, top + 50], to: [research.left + 26, skipped.bottom + 5] } });
  if (research && totals) notes.push({ key: "cost", text: "What this column cost, and how many rows it filled", x: research.left + 112, y: bottom - 100, w: 176,
    arrow: { from: [research.left + 104, bottom - 82], bend: [research.left + 60, bottom - 66], to: [research.left + 58, bottom - 9] } });
  const here = one(".foot .here")?.getBoundingClientRect();
  const inside = notes.filter((n) => n.x >= (n.key === "open" ? box.left : company?.right ?? box.left) && n.x + n.w <= right);
  if (here?.width) {
    // The arrow crosses the totals, so it goes down through a gap between two numbers.
    const words = [...grid.querySelectorAll<HTMLElement>(".rdg-summary-row > *")].map((c) => { const r = document.createRange(); r.selectNodeContents(c); return r.getBoundingClientRect(); });
    const gaps = Array.from({ length: Math.ceil(here.width) }, (_, i) => here.left + i).filter((v) => !words.some((w) => w.width && v > w.left - 9 && v < w.right + 9));
    const x = Math.max(right, here.left - 60), aim = here.left + 46;
    const cross = gaps.sort((a, b) => Math.abs(a - aim) - Math.abs(b - aim))[0] ?? aim;
    inside.push({ key: "here", text: "The real app keeps your tables on your computer", x, y: bottom - 78, w: 186,
      arrow: { from: [Math.min(Math.max(cross + 34, x + 10), x + 150), bottom - 32], bend: [cross, bottom - 20], via: [cross, bottom - 2], to: [cross, here.top - 5] } });
  }
  return { top, left: box.left, width: grid.clientWidth, height: bottom - top, covers, rows: Number(grid.getAttribute("aria-rowcount") ?? 0) - 1 - (totals ? 1 : 0), run: [right, top + 20], notes: inside };
}

/** A curve from the note to what it is about, with an open head. */
function Arrow({ from, bend, via, to }: Note["arrow"]) {
  const before = via ?? bend, angle = Math.atan2(to[1] - before[1], to[0] - before[0]);
  const wing = (turn: number) => `${to[0] - 9 * Math.cos(angle + turn)} ${to[1] - 9 * Math.sin(angle + turn)}`;
  return <path d={`M${from.join(" ")} Q${bend.join(" ")} ${(via ?? to).join(" ")} L${to.join(" ")} M${wing(0.6)} L${to.join(" ")} L${wing(-0.6)}`} />;
}

export function Notes() {
  const [layout, setLayout] = useState<Layout | null>(null);
  const [hidden, setHidden] = useState(false);
  useEffect(() => {
    if (hidden) return;
    const look = () => setLayout((old) => { const now = measure(); return JSON.stringify(old) === JSON.stringify(now) ? old : now; });
    look();
    // Columns are dragged, filtered, and hidden without an event this file could hear.
    const timer = setInterval(look, 250);
    window.addEventListener("resize", look);
    document.addEventListener("scroll", look, true);
    return () => { clearInterval(timer); window.removeEventListener("resize", look); document.removeEventListener("scroll", look, true); };
  }, [hidden]);
  if (hidden || !layout) return null;
  const { top, left, width, height, covers, rows, run, notes } = layout;
  return (
    <aside className="notes" aria-label="How to read the table">
      {covers && <div className="notes-over" style={{ top, left, width, height }} onWheel={(e) => one(".app .grid")?.scrollBy(0, e.deltaY)} />}
      <svg aria-hidden="true">{notes.map((n) => <Arrow key={n.key} {...n.arrow} />)}</svg>
      {notes.map((n) => <p key={n.key} style={{ left: n.x, top: n.y, width: n.w }}>{n.text}</p>)}
      <div className="notes-run" style={{ left: run[0], top: run[1] }}>
        <Button size="sm" variant="primary" icon={<PlayIcon weight="fill" />} onClick={() => appButton()?.click()}>Run all rows</Button>
        <p>Start here: watch it fill in</p>
      </div>
      <button type="button" className="notes-hide" style={{ left: left + 64, top: top + height - 30 }} onClick={() => setHidden(true)}>{covers ? `Hide notes, show all ${rows} rows` : "Hide notes"}</button>
    </aside>
  );
}
