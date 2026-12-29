// The table: headings with their progress and cost, cells by what they hold, and
// everything the hand does on it (picking, dragging, and the menus).

import { useEffect, useMemo, useRef, useState } from "react";
import { DataGrid, Row as GridRow, type CellKeyboardEvent, type Column, type DataGridHandle, type PositionChangeArgs } from "react-data-grid";
import { ArrowDownIcon, ArrowUpIcon, CheckIcon, CurrencyDollarIcon, DotsSixVerticalIcon, ExclamationMarkIcon, NoteIcon, PencilSimpleIcon, PlusIcon, PushPinIcon, StarIcon, TextTIcon, XIcon, type Icon } from "@phosphor-icons/react";
import type { Cell, Row, RunData, Step } from "./api";
import { ADD, ADD_KEY, addsOne, answersOf, checkSource, creditList, FIELD, fieldsOf, isJudge, isRightClick, label, linkOf, NUM, oneLine, REVIEW, shortSource, shortUrl, spentText, toneOf, toReview, TOTALS, unspentText, verdictOf, type CellRange, type Summary } from "./lib";
import { cx, kindOfColumn, kindOfStep, Letter, Linked, Logo, Tag } from "./ui";

export type GridApi = {
  /** Picks a whole column, for the heading's menu. */
  pickColumn: (key: string) => void;
  /** Gives the keyboard back to the cell it was on. False when it was not on one yet. */
  focus: () => boolean;
  /** Puts the keyboard on the first cell. */
  start: () => void;
  /** The column the keyboard is in is about to move: go with it. */
  follow: () => void;
};

export function Grid(props: {
  data: RunData;
  rows: Row[];
  live: boolean;
  totals: boolean;
  selected: { row: number; col: string } | null;
  /** The details are open beside the table, so the row they are about is marked. */
  open: boolean;
  column: string | null;
  hidden: string[];
  pinned: string[];
  sort: { key: string; dir: 1 | -1; by: "text" | "cost" } | null;
  order: string[];
  range: CellRange | null;
  onRange: (range: CellRange | null) => void;
  /** The mouse went down on a cell, or came up again: nothing above the grid may move in between. */
  onHold: (down: boolean) => void;
  fieldsOpen: string[];
  onToggleFields: (step: string) => void;
  editable: string[];
  onEditColumn: (name: string) => void;
  onMoveColumn: (source: string, target: string, keys: string[]) => void;
  onMoveRow: (from: number, to: number) => void;
  onSelect: (row: number, col: string, open: boolean) => void;
  onAdd: () => void;
  onHeaderMenu: (key: string, x: number, y: number) => void;
  onCellMenu: (row: Row, key: string, x: number, y: number) => void;
  onCopyCell: (row: Row, key: string) => void;
  /** Space: the details of this cell opened, or closed when they are open. */
  onSpace: (row: number, col: string) => void;
  /** Filled in by the table, for what sits around it. */
  api: React.MutableRefObject<GridApi>;
}) {
  const { data, rows, live, totals, onSelect, onHeaderMenu, onCellMenu, column, hidden, pinned, sort, order, onMoveColumn, onMoveRow,
    range, onRange, onHold, fieldsOpen, onToggleFields, editable, onEditColumn, onAdd, selected, open, onCopyCell, onSpace, api } = props;
  const handle = useRef<DataGridHandle>(null);
  const first = data.shown_inputs[0];
  // Who the row is stays in the first column; the rest of the list is in the side panel.
  // A table that has not run yet is only its list, so all of it shows.
  const rest = data.summary.mode === "list" ? data.shown_inputs.slice(1)
    : data.shown_inputs.slice(1).filter((h) => !["first_name", "title", "company_website", "company_domain", "website", "domain", "email"].includes(h));
  const n = data.rows.length;
  // Dragging a row by its number: plain pointer events, so it works the same everywhere.
  const [dragRow, setDragRow] = useState<{ from: number; over: number | null; x: number; y: number } | null>(null);
  // The cells are built once and kept; this ref always points at the latest mover.
  const moveRef = useRef(onMoveRow);
  moveRef.current = onMoveRow;
  const rowUnder = (x: number, y: number): number | null => {
    const el = document.elementFromPoint(x, y)?.closest('[role="row"]');
    const num = el?.querySelector(".rn")?.textContent?.replace(/\D/g, "");
    return num ? Number(num) : null;
  };
  // A press that does not move is a click on the number, and picks the whole row.
  const startRowDrag = (from: number, x: number, y: number, shift: boolean, one: boolean) => {
    let moved = false;
    const move = (e: PointerEvent) => {
      if (!moved && Math.abs(e.clientX - x) < 5 && Math.abs(e.clientY - y) < 5) return;
      moved = true;
      document.body.classList.add("dragging-row");
      setDragRow({ from, over: rowUnder(e.clientX, e.clientY), x: e.clientX, y: e.clientY });
    };
    const up = (e: PointerEvent) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      document.body.classList.remove("dragging-row");
      if (!moved) { pickRowsRef.current(from, shift, one); return; }
      const to = rowUnder(e.clientX, e.clientY);
      setDragRow(null);
      if (to && to !== from) moveRef.current(from, to);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };
  // Picking a block of cells: press and drag in any direction, or click one and shift-click another.
  type At = { col: string; row: number };
  // A pick runs from its anchor, which stays, to its head, which Shift and the arrows move.
  const anchor = useRef<At | null>(null);
  const head = useRef<At | null>(null);
  const standing = useRef<At | null>(null); // the cell the keyboard is on
  const skipClick = useRef(false);
  const rowsRef = useRef(rows);
  rowsRef.current = rows;
  const rangeRef = useRef(range);
  rangeRef.current = range;
  // The columns as they stand on screen, left to right: the grid puts frozen ones first.
  const keysRef = useRef<string[]>([]);
  const cellUnder = (x: number, y: number): At | null => {
    const cell = document.elementFromPoint(x, y)?.closest('[role="gridcell"]');
    const row = rowUnder(x, y);
    const col = keysRef.current[Number(cell?.getAttribute("aria-colindex") || 0) - 1];
    return row && col && col !== NUM && col !== ADD ? { col, row } : null;
  };
  const between = (a: At, b: At): CellRange | null => {
    const list = rowsRef.current.map((r) => r.row);
    const keys = keysRef.current.filter((k) => k !== NUM && k !== ADD);
    const i = list.indexOf(a.row), j = list.indexOf(b.row), p = keys.indexOf(a.col), q = keys.indexOf(b.col);
    if (i < 0 || j < 0 || p < 0 || q < 0) return null;
    return { cols: keys.slice(Math.min(p, q), Math.max(p, q) + 1), rows: list.slice(Math.min(i, j), Math.max(i, j) + 1) };
  };
  const alike = <T,>(a: T[], b: T[]) => a.length === b.length && a.every((x, i) => x === b[i]);
  const same = (a: CellRange | null, b: CellRange | null) => !!a && !!b && alike(a.rows, b.rows) && alike(a.cols, b.cols);
  const dataKeys = () => keysRef.current.filter((k) => k !== NUM && k !== ADD);
  // Rows and columns picked one by one, apart from the block between anchor and head. They stay while that block changes.
  const NONE: CellRange = { rows: [], cols: [] };
  const kept = useRef<CellRange>(NONE);
  /** The block between two cells, together with what was picked apart from it. */
  const withKept = (a: At, b: At): CellRange | null => {
    const block = between(a, b), { rows: r, cols: c } = kept.current;
    if (!block || (!r.length && !c.length)) return block;
    const inRows = new Set([...r, ...block.rows]), inCols = new Set([...c, ...block.cols]);
    return { rows: rowsRef.current.map((x) => x.row).filter((x) => inRows.has(x)), cols: dataKeys().filter((k) => inCols.has(k)) };
  };
  const pick = (a: At, b: At, keep: CellRange = NONE) => {
    anchor.current = a;
    head.current = b;
    kept.current = keep;
    onRange(a.row === b.row && a.col === b.col && !keep.rows.length && !keep.cols.length ? null : withKept(a, b));
  };
  /** What was picked one by one, as long as the pick is still on screen: Escape or a filter lets go of it too. */
  const keptNow = () => (rangeRef.current ? kept.current : NONE);
  const placeOf = (at: At) => ({ rowIdx: rowsRef.current.findIndex((r) => r.row === at.row), idx: keysRef.current.indexOf(at.col) });
  const standOn = (at: At) => handle.current?.setActivePosition(placeOf(at), { shouldFocus: true });
  /** Where the pick on screen starts and ends, or the cell itself when nothing is picked. */
  const ends = (at: At): { a: At; b: At } => {
    const now = rangeRef.current;
    if (!now) return { a: at, b: at };
    if (anchor.current && head.current && same(withKept(anchor.current, head.current), now)) return { a: anchor.current, b: head.current };
    return { a: { row: now.rows[0], col: now.cols[0] }, b: { row: now.rows[now.rows.length - 1], col: now.cols[now.cols.length - 1] } };
  };
  /** One more row or column in the pick, or one less when it was in it: what is picked after that, and the one the next Shift
   *  starts from. A pick that runs the other way (whole columns, when a row is added) is let go of first. */
  const oneMore = <T,>(all: T[], now: T[] | undefined, whole: boolean, one: T): { left: T[]; from: T | undefined; added: boolean } => {
    const on = new Set(now && (whole || now.length < all.length) ? now : []);
    const added = !on.delete(one);
    const left = all.filter((x) => on.has(x)), at = all.indexOf(one);
    return { left, added, from: added ? one : left.filter((x) => all.indexOf(x) < at).pop() ?? left[0] };
  };
  const pickRows = (row: number, shift: boolean, one = false) => {
    const keys = dataKeys();
    if (live || !keys.length) return;
    const left = keys[0], right = keys[keys.length - 1];
    if (one && !shift) {
      const now = rangeRef.current;
      const next = oneMore(rowsRef.current.map((r) => r.row), now?.rows, keys.every((k) => now?.cols.includes(k)), row);
      if (next.from === undefined) { kept.current = NONE; onRange(null); return; }
      pick({ row: next.from, col: left }, { row: next.from, col: right }, { rows: next.left, cols: [] });
      if (!next.added) return; // the table stays where it is
    } else {
      const from = shift && anchor.current ? anchor.current.row : row;
      pick({ row: from, col: left }, { row, col: right }, { rows: shift ? keptNow().rows : [], cols: [] });
    }
    standOn({ row, col: standing.current && keys.includes(standing.current.col) ? standing.current.col : keys[0] });
  };
  const pickRowsRef = useRef(pickRows);
  pickRowsRef.current = pickRows;
  const pickCols = (key: string, shift: boolean, one = false) => {
    const list = rowsRef.current;
    if (live || !list.length) return;
    const top = list[0].row, bottom = list[list.length - 1].row, whole = rangeRef.current?.rows.length === list.length;
    if (one && !shift) {
      const next = oneMore(dataKeys(), rangeRef.current?.cols, whole, key);
      if (next.from === undefined) { kept.current = NONE; onRange(null); return; }
      pick({ row: top, col: next.from }, { row: bottom, col: next.from }, { rows: [], cols: next.left });
      if (!next.added) return;
    } else {
      // Shift reaches on from a column already picked whole; from anything else it picks just this one.
      const reach = shift && !!anchor.current && whole;
      pick({ row: top, col: reach ? anchor.current!.col : key }, { row: bottom, col: key }, { rows: [], cols: reach ? keptNow().cols : [] });
    }
    // The keyboard follows into the column without losing its row.
    standOn({ row: list.some((r) => r.row === standing.current?.row) ? standing.current!.row : list[0].row, col: key });
  };
  const pickColsRef = useRef(pickCols);
  pickColsRef.current = pickCols;
  api.current = {
    pickColumn: (key) => pickCols(key, false),
    focus: () => {
      const cell = handle.current?.element?.querySelector<HTMLElement>(':scope > [role="row"] > [role="gridcell"][tabindex="0"]');
      if (!cell || !rowsRef.current.some((r) => r.row === standing.current?.row)) return false;
      cell.focus({ preventScroll: true });
      return true;
    },
    follow: () => { following.current = true; },
    start: () => { const keys = dataKeys(); if (keys.length && rowsRef.current.length) standOn({ row: rowsRef.current[0].row, col: keys[0] }); },
  };

  /** The keys of any spreadsheet, and Clay's: arrows move, Shift picks, Cmd or Ctrl goes to the
   *  edge, Cmd+A is everything, Shift+Space the row, Ctrl+Space the column, Space opens and closes the details. */
  const onKeys = (on: At, e: CellKeyboardEvent) => {
    const keys = dataKeys(), list = rowsRef.current;
    if (!keys.length || !list.length || e.altKey) return;
    const at = keys.includes(on.col) ? on : { row: on.row, col: on.col === ADD ? keys[keys.length - 1] : keys[0] };
    const edge = e.metaKey || e.ctrlKey;
    const top = list[0].row, bottom = list[list.length - 1].row, left = keys[0], right = keys[keys.length - 1];
    const page = Math.max(1, Math.floor((handle.current?.element?.clientHeight || 400) / 34) - 4);
    const by: Record<string, [number, number]> = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1],
      PageUp: [-page, 0], PageDown: [page, 0], Home: [0, -keys.length], End: [0, keys.length] };
    const all = edge && !e.shiftKey && e.key.toLowerCase() === "a";
    if (!all && e.key !== " " && !by[e.key]) return;
    e.preventGridDefault();
    e.preventDefault();
    if (all) { if (!live) pick({ row: top, col: left }, { row: bottom, col: right }); return; }
    const { a, b } = ends(at);
    if (e.key === " ") {
      if (!e.shiftKey && !e.ctrlKey) { onSpace(at.row, at.col); return; }
      if (live) return;
      if (e.shiftKey) pick({ row: a.row, col: left }, { row: b.row, col: right }, { rows: keptNow().rows, cols: [] });
      else pick({ row: top, col: a.col }, { row: bottom, col: b.col }, { rows: [], cols: keptNow().cols });
      return;
    }
    const grow = e.shiftKey && !live;
    const from = grow ? b : at;
    const [down, over] = by[e.key];
    const go = (i: number, step: number, last: number) => (edge && step ? (step < 0 ? 0 : last) : Math.min(last, Math.max(0, i + step)));
    const to = { row: list[go(list.findIndex((r) => r.row === from.row), down, list.length - 1)].row, col: keys[go(keys.indexOf(from.col), over, keys.length - 1)] };
    if (grow) {
      pick(a, to, keptNow());
      handle.current?.scrollToCell(down ? { rowIdx: placeOf(to).rowIdx } : { idx: placeOf(to).idx });
    } else {
      anchor.current = head.current = to;
      kept.current = NONE;
      if (rangeRef.current) onRange(null);
      standOn(to);
    }
  };
  const startRange = (key: string, row: number, shift: boolean): boolean => {
    if (shift && anchor.current && (anchor.current.col !== key || anchor.current.row !== row)) {
      pick(anchor.current, { col: key, row });
      skipClick.current = true;
      return true;
    }
    anchor.current = head.current = { col: key, row };
    kept.current = NONE;
    onHold(true);
    if (rangeRef.current) onRange(null);
    const move = (e: PointerEvent) => {
      const over = cellUnder(e.clientX, e.clientY);
      if (!over || !anchor.current) return;
      head.current = over;
      if (over.row === anchor.current.row && over.col === anchor.current.col) { if (rangeRef.current) onRange(null); return; }
      const next = between(anchor.current, over);
      if (next && !same(next, rangeRef.current)) onRange(next);
      skipClick.current = true;
      handle.current?.element?.setAttribute("data-picking", "");
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
      onHold(false);
      setTimeout(() => { skipClick.current = false; handle.current?.element?.removeAttribute("data-picking"); }, 60);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
    return false;
  };
  const inRange = useMemo(() => new Set(range?.rows || []), [range]);
  // Every run of picked rows is framed on its own: where one starts and where it ends, as the rows stand on screen.
  const [tops, bottoms] = useMemo(() => {
    const ends: [Set<number>, Set<number>] = [new Set(), new Set()];
    if (range) rows.forEach((r, i) => {
      if (!inRange.has(r.row)) return;
      if (!inRange.has(rows[i - 1]?.row)) ends[0].add(r.row);
      if (!inRange.has(rows[i + 1]?.row)) ends[1].add(r.row);
    });
    return ends;
  }, [range, inRange, rows]);
  const colsInRange = useMemo(() => new Set(range?.cols || []), [range]);
  const stepFields = useMemo(() => Object.fromEntries(data.steps.map((s) => [s.name, fieldsOf(data, s.name)])), [data]);
  // Steps that answer in a word or two (yes, no, high) show their answers as tags.
  const answers = useMemo(() => Object.fromEntries(data.steps.map((s) => [s.name, answersOf(data, s)])), [data]);
  const counts = useMemo(() => ({
    approve: data.rows.filter((r) => r.decision === "approve").length,
    reject: data.rows.filter((r) => r.decision === "reject").length,
    open: data.rows.filter((r) => r.decision || toReview(data, r)).length,
  }), [data]);

  const columns = useMemo<Column<Row, Summary>[]>(() => {
    const openAt = (key: string) => (e: React.MouseEvent) => { e.preventDefault(); e.stopPropagation(); onHeaderMenu(key, e.clientX, e.clientY); };
    // A click opens the column's menu under its heading; dragging the heading moves the column.
    const openUnder = (key: string) => (e: React.MouseEvent) => {
      e.stopPropagation();
      if (e.shiftKey || addsOne(e)) { pickColsRef.current(key, e.shiftKey, addsOne(e)); return; }
      const box = e.currentTarget.getBoundingClientRect();
      onHeaderMenu(key, box.left + 4, box.top + 34);
    };
    const quiet = (e: React.SyntheticEvent) => e.stopPropagation();
    const header = (key: string, text: string, Glyph: Icon, meta: React.ReactNode, more?: { edit?: boolean; fields?: number; open?: boolean }) => () => (
      <div className={cx("hcell", column === key && "sel")} onContextMenu={openAt(key)} onClick={openUnder(key)}>
        <div className="hname"><Glyph className="hicon" /><span className="htext" title={text}>{text}</span>
          {sort?.key === key && <span className="sortmark">{sort.by === "cost" ? <CurrencyDollarIcon /> : sort.dir === 1 ? <ArrowUpIcon /> : <ArrowDownIcon />}</span>}
          {pinned.includes(key) && <PushPinIcon className="pinmark" />}
          {more?.edit && <button type="button" className="hedit" title="Edit this column" aria-label={`Edit ${text}`}
            onPointerDown={quiet} onMouseDown={quiet} onClick={(e) => { e.stopPropagation(); onEditColumn(key); }}><PencilSimpleIcon /></button>}
        </div>
        <div className="hmeta">{meta}
          {more?.fields ? <button type="button" className="hfields" title={more.open ? "Fold its fields back into this column" : "Show what else this step returned, each as its own column"}
            onPointerDown={quiet} onMouseDown={quiet} onClick={(e) => { e.stopPropagation(); onToggleFields(key); }}>{more.open ? "Fold" : `+${more.fields}`}</button> : null}
        </div>
      </div>
    );
    const progress = (stats: Step["stats"], paid: string) => {
      const total = Math.max(1, data.rows.length);
      const good = ((stats.ok ?? 0) / total) * 100, bad = ((stats.error ?? 0) / total) * 100;
      return <><span className="meter" title={`${stats.ok ?? 0} filled${stats.error ? `, ${stats.error} failed` : ""}${stats.skipped ? `, ${stats.skipped} skipped` : ""}`}><i style={{ width: `${good}%` }} /><u style={{ width: `${bad}%` }} /></span>{Math.round(good)}%<span className="hcost" title={creditList(stats.credits, data.summary.credit_names).join(", ") || undefined}>{paid}</span></>;
    };
    const cols: Column<Row, Summary>[] = [
      {
        key: NUM, name: "", width: 48, frozen: true, resizable: false,
        renderCell: ({ row }) => (
          <span className={cx("rn grip", !live && row.decision && "decided")} title={`${live || !row.decision ? "" : `Row ${row.row}, ${row.decision === "approve" ? "approved" : "rejected"}. `}Click to select this row, ${ADD_KEY}+click to select several, drag to move it`}
            onPointerDown={(e) => { if (e.button === 0 && !isRightClick(e)) { e.preventDefault(); e.stopPropagation(); startRowDrag(row.row, e.clientX, e.clientY, e.shiftKey, addsOne(e)); } }}>
            {!live && row.decision ? (row.decision === "approve" ? <CheckIcon weight="bold" /> : <XIcon weight="bold" />) : <DotsSixVerticalIcon weight="bold" />}<b>{row.row}</b>
          </span>
        ),
        renderSummaryCell: () => null,
      },
    ];
    if (first) {
      cols.push({
        key: `in:${first}`, name: label(first), width: 220,
        renderHeaderCell: header(`in:${first}`, label(first), kindOfColumn("input", { header: first })[0], "From your list"),
        renderCell: ({ row }) => {
          const name = row.inputs[first] || "";
          const site = shortUrl(row.inputs.company_domain || row.inputs.company_website || row.inputs.domain || row.inputs.website || "");
          return (
            <div className="co">
              <Letter name={name} />
              <span className="nm">{name.replace(/,$/, "")}</span>
              {site && <Linked className="dom" text={site} column="website" />}
            </div>
          );
        },
        renderSummaryCell: () => <span className="sum"><b>{n.toLocaleString()}</b> {n === 1 ? "row" : "rows"}</span>,
      });
    }
    for (const h of rest) {
      cols.push({
        key: `in:${h}`, name: label(h), width: 150,
        renderHeaderCell: header(`in:${h}`, label(h), kindOfColumn("input", { header: h })[0], "From your list"),
        renderCell: ({ row }) => <div className="cv"><Linked className="t" text={row.inputs[h] || ""} column={h}>{shortUrl(row.inputs[h] || "")}</Linked></div>,
        renderSummaryCell: () => null,
      });
    }
    for (const step of data.steps) {
      const judge = isJudge(step);
      const stats = step.stats || {};
      const cost = stats.cost_usd || 0;
      const spent = spentText(cost, stats.credits, cost < 1 ? 4 : 2);
      cols.push({
        key: step.name, name: label(step.name), width: judge || answers[step.name] ? 156 : step.type === "check" || step.type === "verify" ? 150 : step.type === "fetch" ? 220 : step.type === "ai" || step.type === "written" ? 300 : 250,
        renderHeaderCell: header(step.name, label(step.name), kindOfStep(step)[0], data.summary.mode === "list" ? "Not run yet" : progress(stats, (step.type === "verify" ? spent.replace(/ credits?$/, " cr.") : spent) || (live ? "" : unspentText(step, stats))),
          { edit: editable.includes(step.name), fields: live ? 0 : stepFields[step.name]?.length || 0, open: fieldsOpen.includes(step.name) }),
        renderCell: ({ row }) => <StepCell step={step} cell={row.cells[step.name]} edited={step.name === data.edit_column ? row.edited : null} live={live} tags={!!answers[step.name]} passed={step.type === "check" && oneLine(row.cells[checkSource(step) || ""]?.value || "") === oneLine(row.cells[step.name]?.value || "")} />,
        renderSummaryCell: () => {
          if (judge) {
            const v = data.rows.map((r) => verdictOf(r.cells[step.name]));
            return <span className="sum"><b>{v.filter((x) => x === "pass").length}</b> pass, {v.filter((x) => x === "fail").length} fail</span>;
          }
          if (data.summary.mode === "list") return null;
          return <span className="sum">{(spent || !live) && <b title={creditList(stats.credits, data.summary.credit_names).join(", ") || undefined}>{spent || unspentText(step, stats)}</b>} {(stats.ok ?? 0).toLocaleString()} filled</span>;
        },
      });
      // What else the step returned (a contact's title, the reason beside a yes or no), each as its own column.
      if (fieldsOpen.includes(step.name)) {
        for (const field of stepFields[step.name] || []) {
          const key = `${FIELD}${step.name}:${field}`;
          const text = `${label(step.name)} · ${label(field)}`;
          cols.push({
            key, name: text, width: 200,
            renderHeaderCell: header(key, text, TextTIcon, `From ${label(step.name)}`),
            renderCell: ({ row }) => <div className="cv"><Linked className="t" text={String(row.cells[step.name]?.fields?.[field] ?? "")} column={`${step.name} ${field}`}>{shortUrl(oneLine(String(row.cells[step.name]?.fields?.[field] ?? "")))}</Linked></div>,
            renderSummaryCell: () => null,
          });
        }
      }
    }
    if (data.edit_column) {
      cols.push({
        key: REVIEW, name: "Your review", width: 140,
        renderHeaderCell: header(REVIEW, "Your review", StarIcon, `${counts.approve + counts.reject} of ${counts.open.toLocaleString()} done`),
        renderCell: ({ row }) => (
          <div className="cv">
            {row.decision === "approve" && <Tag tone="ok" icon={<CheckIcon weight="bold" />}>Approved</Tag>}
            {row.decision === "reject" && <Tag tone="no" icon={<XIcon weight="bold" />}>Rejected</Tag>}
            {row.edited && <Tag tone="plain" title="You edited the text">Edited</Tag>}
            {row.note && <NoteIcon className="notemark"><title>{row.note}</title></NoteIcon>}
          </div>
        ),
        renderSummaryCell: () => <span className="sum"><b>{counts.approve}</b> approved</span>,
      });
    }
    cols.push({
      key: ADD, name: "Add column", width: 132, resizable: false,
      renderHeaderCell: () => <button type="button" className="addcol" onClick={onAdd}><PlusIcon weight="bold" />Add column</button>,
      renderCell: () => null,
      renderSummaryCell: () => null,
    });
    // Columns dragged into a new order keep it; hidden ones go; pinned ones freeze on the left.
    const at = new Map(order.map((k, i) => [k, i]));
    const natural = new Map(cols.map((c, i) => [String(c.key), i]));
    const placed = [...cols].sort((a, b) => {
      const ka = String(a.key), kb = String(b.key);
      if (ka === NUM || kb === ADD) return -1;
      if (kb === NUM || ka === ADD) return 1;
      return (at.get(ka) ?? 1000 + natural.get(ka)!) - (at.get(kb) ?? 1000 + natural.get(kb)!);
    });
    const onShow = placed.filter((c) => !hidden.includes(String(c.key)));
    const fixed = (key: string) => key === NUM || pinned.includes(key);
    const across = [...onShow.filter((c) => fixed(String(c.key))), ...onShow.filter((c) => !fixed(String(c.key)))].map((c) => String(c.key));
    return onShow
      .map((c) => {
        const key = String(c.key);
        const movable = key !== NUM && key !== ADD;
        const place = across.indexOf(key);
        // A decision colours the row number and the column beside it, whichever that is: both stay in view with the details open.
        const says = (row: Row) => (key !== ADD && place < 2 && !live && row.decision ? `said-${row.decision}` : "");
        const edge = colsInRange.has(key) ? cx("inrange", !colsInRange.has(across[place - 1]) && "first", !colsInRange.has(across[place + 1]) && "last") : "";
        return { ...c, draggable: movable, frozen: fixed(key),
          // Each block is framed on all four sides: its first and last rows carry the top and bottom lines.
          cellClass: (row: Row) => cx(says(row), movable && edge && inRange.has(row.row) && cx(edge, tops.has(row.row) && "edge-top", bottoms.has(row.row) && "edge-bottom")) || undefined };
      });
  }, [data, first, rest, n, counts, column, onHeaderMenu, hidden, pinned, sort, order, live, inRange, colsInRange, tops, bottoms, fieldsOpen, stepFields, editable, onToggleFields, onEditColumn, onAdd, answers]);
  keysRef.current = [...columns.filter((c) => c.frozen), ...columns.filter((c) => !c.frozen)].map((c) => String(c.key));

  // A column pinned or unpinned with P takes the keyboard along, so P again puts it back.
  const following = useRef(false);
  useEffect(() => {
    if (!following.current) return;
    following.current = false;
    const at = standing.current && placeOf(standing.current);
    if (at && at.rowIdx >= 0 && at.idx >= 0) handle.current?.setActivePosition(at, { shouldFocus: true });
  }, [pinned]);

  // Moving on from the panel or with A and R brings the next cell into view.
  const shownKey = selected ? `${selected.row}:${selected.col}` : "";
  const seen = useRef(shownKey);
  useEffect(() => {
    if (!selected || seen.current === shownKey) return;
    seen.current = shownKey;
    const rowIdx = rowsRef.current.findIndex((r) => r.row === selected.row);
    const idx = keysRef.current.indexOf(selected.col);
    if (rowIdx < 0) return;
    const el = document.activeElement;
    const ours = !!handle.current?.element?.contains(el) || (el === document.body && !!standing.current);
    if (idx >= 0) {
      standing.current = selected;
      handle.current?.setActivePosition({ rowIdx, idx }, { shouldFocus: ours });
    } else handle.current?.scrollToCell({ rowIdx });
  }, [selected, shownKey]);

  const onPosition = (args: PositionChangeArgs<Row, Summary>) => {
    if (args.row && args.column) standing.current = { row: args.row.row, col: String(args.column.key) };
    // Moving with the keys follows along in an open panel but never opens it.
    if (args.row && args.column && args.column.key !== ADD && args.column.key !== NUM) onSelect(args.row.row, args.column.key, false);
  };

  return (
    <>
    {dragRow && <div className="dragghost" style={{ left: dragRow.x + 12, top: dragRow.y + 8 }}>Moving row {dragRow.from}{dragRow.over && dragRow.over !== dragRow.from ? `, to where row ${dragRow.over} is` : ""}</div>}
    <DataGrid
      className="rdg-light grid"
      rowClass={(r) => cx(open && selected?.row === r.row && "onrow", !live && r.decision === "reject" && "rejected")}
      columns={columns}
      rows={rows}
      getRowKey={(r) => r.row}
      ref={handle}
      rowHeight={34}
      headerRowHeight={58}
      summaryRowHeight={32}
      bottomSummaryRows={totals ? TOTALS : undefined}
      defaultColumnOptions={{ resizable: true }}
      onActivePositionChange={onPosition}
      onCellKeyDown={(args, event) => {
        if (args.mode === "ACTIVE" && args.row && args.column) onKeys({ row: args.row.row, col: String(args.column.key) }, event);
      }}
      onCellCopy={({ row, column: col }, event) => {
        const key = String(col.key);
        if (rangeRef.current || key === NUM || key === ADD || window.getSelection()?.toString()) return;
        event.preventDefault();
        onCopyCell(row, key);
      }}
      onCellMouseDown={({ row, column: col }, event) => {
        const key = String(col.key);
        if (event.button !== 0 || key === ADD || key === NUM || live) return;
        if (startRange(key, row.row, event.shiftKey)) { event.preventGridDefault(); event.preventDefault(); }
      }}
      onCellClick={({ row, column: col }) => {
        if (skipClick.current) { skipClick.current = false; return; }
        if (col.key !== ADD && col.key !== NUM) onSelect(row.row, col.key, true);
      }}
      onColumnsReorder={(source, target) => {
        if (target === NUM || target === ADD) return;
        onMoveColumn(source, target, columns.map((c) => String(c.key)).filter((k) => k !== NUM && k !== ADD));
      }}
      renderers={{
        renderRow: (key, rowProps) => (
          <GridRow key={key} {...rowProps} className={cx(rowProps.className, dragRow && dragRow.over === rowProps.row.row && "droptarget")} />
        ),
      }}
      onCellContextMenu={({ row, column: col }, event) => {
        if (col.key === ADD) return;
        event.preventGridDefault();
        event.preventDefault();
        onCellMenu(row, String(col.key), event.clientX, event.clientY);
      }}
    />
    </>
  );
}

export function missText(step: Step): string {
  const job = String(step.config.job || "");
  return ({ work_email: "No email found", personal_email: "No email found", any_email: "No email found", phone: "No phone found",
    linkedin_url: "No profile found", company_linkedin: "No page found" } as Record<string, string>)[job] || "Not found";
}

/** The mark in front of an address: checked and safe, risky, or not checked. */
function Mark({ check }: { check?: string }) {
  if (check === "safe") return <span className="mark ok" title="Checked: safe to send"><CheckIcon weight="bold" /></span>;
  if (check === "risky") return <span className="mark warn" title="Risky: kept as the best found"><ExclamationMarkIcon weight="bold" /></span>;
  if (check === "unchecked" || check === "unknown") return <span className="mark none" title="Not checked"><ExclamationMarkIcon weight="bold" /></span>;
  return null;
}

const VERDICT = { safe: "ok", risky: "warn", invalid: "no", unknown: "skip" } as const;
const YES = <CheckIcon weight="bold" />, NO = <XIcon weight="bold" />;

function StepCell({ step, cell, edited, live, tags, passed }: { step: Step; cell: Cell | undefined; edited: string | null; live?: boolean; tags: boolean; passed: boolean }) {
  if (!cell) return live ? <div className="cv"><span className="pending" /></div> : null;
  const value = cell.value?.trim() || "";
  const cost = spentText(cell.cost, cell.credits);
  let inner: React.ReactNode;
  let by: string | undefined;
  if (cell.status === "error") {
    inner = <Tag tone="no" icon={NO} title={cell.error}>Failed</Tag>;
  } else if (cell.status === "skipped") {
    inner = <Tag tone="skip" title={cell.error}>Skipped</Tag>;
  } else if (cell.status === "not_run") {
    inner = <Tag tone="skip" title={cell.error}>Not run</Tag>;
  } else if (isJudge(step)) {
    const v = verdictOf(cell);
    inner = v ? <Tag tone={v === "pass" ? "ok" : v === "fail" ? "no" : "warn"} icon={v === "pass" ? YES : v === "fail" ? NO : undefined}>{v === "pass" ? "Pass" : v === "fail" ? "Fail" : "Close"}</Tag> : <Tag tone="skip">Skipped</Tag>;
  } else if (edited) {
    inner = <><Tag tone="plain">Yours</Tag><span className="t">{oneLine(edited)}</span></>;
  } else if (!value && (step.type === "waterfall" || step.type === "enrich")) {
    inner = <><span className="t miss">{missText(step)}</span>{cell.tried?.length ? <span className="aside">{cell.tried.length} tried</span> : null}</>;
  } else if (!value) {
    inner = step.type === "check" && cell.fields?.flags
      ? <Tag tone="warn" title={cell.fields.notes || cell.fields.flags}>Blanked: {cell.fields.flags.replace(/_/g, " ")}</Tag>
      : <span className="t miss">{step.type === "ai" ? "No answer" : "Empty"}</span>;
  } else if (step.type === "name_email") {
    const v = value.toLowerCase();
    inner = <Tag tone={v === "match" ? "ok" : v === "no match" ? "no" : v === "partial" ? "warn" : "skip"} icon={v === "match" ? YES : v === "no match" ? NO : undefined}>{label(value)}</Tag>;
  } else if (step.type === "verify") {
    inner = <Tag tone={VERDICT[value.toLowerCase() as keyof typeof VERDICT] || "skip"} icon={value === "safe" ? YES : value === "invalid" ? NO : undefined}>{label(value)}</Tag>;
  } else if (passed) {
    // The check changed nothing: the text is in the column it read.
    inner = <Tag tone={cell.fields?.flags ? "warn" : "ok"} icon={YES} title={cell.fields?.notes || value}>Pass</Tag>;
  } else if (tags) {
    const tone = toneOf(value);
    inner = <Tag tone={tone} icon={tone === "ok" ? YES : tone === "no" ? NO : undefined}>{label(value)}</Tag>;
  } else {
    if (step.type === "waterfall") by = cell.fields?.found_by || (cell.source ? shortSource(cell.source) : undefined);
    else if (step.type === "enrich") by = String(step.config.provider || "");
    inner = <>{step.type === "waterfall" && <Mark check={cell.fields?.check} />}<Linked className="t" text={value} column={`${step.name} ${step.config.job || ""}`}>{linkOf(value) ? shortUrl(value) : oneLine(value)}</Linked></>;
  }
  return <div className="cv">{inner}{(by || cost) && <span className={cx("end", !!by && "has")}>{cost && <span className="cost">{cost}</span>}{by && <Logo name={by} />}</span>}</div>;
}
