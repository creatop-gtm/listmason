"""Command line. Built for agents: every command takes --json, problems come
back as a list, and nothing asks a question.

    listmason types                         what column types exist and their keys
    listmason check  SPEC --csv LIST        validate, touch nothing, estimate cost
    listmason sample SPEC --csv LIST        run a small, evenly spread sample
    listmason run    SPEC --csv LIST        run the list (needs a sample first)

    SPEC may also be a table's name, found under --root (or $LISTMASON_ROOT, or here);
    --csv may be left out when the spec names its own list.

    listmason tables                        every folder and the tables in it
    listmason folder new NAME               a new, empty folder for tables
    listmason table new NAME --csv LIST     a new table from a list, with no columns yet
    listmason table move NAME --to FOLDER   a table, with its runs, into another folder
    listmason go TABLE --words "..."        the owner's go on the table's sample, in their words
    listmason download TABLE                a run's results as a CSV for a sending tool
    listmason cells write TABLE COLUMN --from F   cells written outside a run (by an agent or a person)
                                         into a column of the table, made a written column if new
    listmason send TABLE --to W --campaign C   what sending the rows to an Apollo sequence or an
                                         Instantly campaign would do; with
                                         --words "...", the owner's word, it sends them
    listmason show   RUN_DIR                summary and a preview of the new columns
    listmason review export RUN_DIR         a table for a person to review
    listmason review page   RUN_DIR         one HTML file to read the run and decide on it
    listmason review apply  RUN_DIR FILE    what they did, recorded and made to stick
    listmason open   [FOLDER]               the table app in the browser, on this machine only
    listmason app    [FOLDER]               the same, kept running in the background, for a launcher

Exit codes:
    0  fine
    1  the spec or list has problems (printed as a list), nothing ran
    2  the command line itself was wrong
    3  the run stopped at the cost cap, or at a provider's credit limit
    4  the run finished, but a column failed on most of its rows
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

from . import __version__, credits, env, review, review_page, runner, spec as specs, table as tables
from .cache import Cache
from .columns import registry as load_registry
from .columns.base import Context


def _usd(amount: float) -> str:
    """Cents for real money, more places for the fractions of a cent a small run costs."""
    return f"${amount:.4f}" if 0 < amount < 0.10 else f"${amount:.2f}"


def _emit(args, payload: dict, text: str) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False) if getattr(args, "json", False) else text)


def _fail(args, problems: list[str]) -> int:
    _emit(args, {"ok": False, "problems": problems},
          "Cannot run:\n" + "\n".join(f"  - {p}" for p in problems))
    return 1


def _root(args) -> Path:
    """The folder of tables: --root, else $LISTMASON_ROOT, else here."""
    return Path(getattr(args, "root", None) or os.environ.get("LISTMASON_ROOT") or ".").resolve()


def _locate(args) -> tuple[Path, Path | None]:
    """(spec path, list path). SPEC may be a path or a table's name under the root;
    the list is --csv, or else the one the spec names."""
    from . import app_server
    spec_path = Path(args.spec)
    list_path = Path(args.csv) if getattr(args, "csv", None) else None
    if not spec_path.is_file() and spec_path.suffix != ".toml" and "/" not in args.spec:
        found, its_list = app_server._table(_root(args), args.spec)
        return found, list_path or its_list
    if list_path is None:
        list_path = app_server._declared_list(spec_path) if spec_path.is_file() else None
    return spec_path, list_path


def _prepare(args, sample: bool):
    """Load everything and validate it. Returns (state, None) or (None, exit code)."""
    from . import app_server
    try:
        spec_path, list_path = _locate(args)
    except app_server.NotFound as exc:
        return None, _fail(args, [str(exc)])
    if list_path is None:
        return None, _fail(args, ["no list: pass --csv, or name the list in the spec (list = \"file.csv\")"])
    args.spec, args.csv = str(spec_path), str(list_path)
    try:
        spec = specs.load(spec_path)
        table = tables.read(Path(args.csv))
    except (specs.SpecError, tables.TableError) as exc:
        return None, _fail(args, [str(exc)])
    registry = load_registry()
    ctx = Context(pricing=spec.pricing, env=env.load(spec_path, args.env_file), sample=sample,
                  base=spec_path.resolve().parent)
    problems = specs.check(spec, table, registry, ctx)
    if not problems:
        try:
            from .template import Resolver
            table = specs.rows_to_run(spec, table)
            tables.row_keys(table, Resolver(table.headers).resolve(spec.key) if spec.key else None)
        except tables.TableError as exc:
            problems.append(str(exc))
    if problems:
        return None, _fail(args, problems)
    return (spec, table, registry, ctx), None


def _out_root(args, spec) -> Path:
    return Path(args.out) if args.out else spec.path.resolve().parent / "runs" / spec.name


def _credits(summary: dict, which: str) -> str:
    """ "FullEnrich 4,800, DeBounce 1,000": one count per provider, never added together."""
    names = summary.get("credit_names") or {}
    return ", ".join(f"{names.get(p, p)} {n:,}" for p, n in summary[which].items())


def _summary_text(summary: dict) -> str:
    lines = [
        f"{summary['spec']} ({summary['mode']}): {summary['status']}"
        + (f" (failing: {', '.join(summary['failing_columns'])})" if summary.get("failing_columns") else ""),
        f"  rows: {summary['rows_processed']} of {summary['rows_in_list']}"
        + (f" ({summary['duplicates_left_out']} duplicate rows left out, by {', '.join(summary.get('dedupe') or [])})"
           if summary.get("duplicates_left_out") else ""),
        f"  cost: {_usd(summary['cost_usd'])} of a ${summary['max_usd']:.2f} cap",
    ]
    if summary.get("credits"):
        lines.append("  credits: " + _credits(summary, "credits"))
    if summary.get("stopped_at") not in (None, "", "usd"):
        at = summary["stopped_at"]
        lines.append(f"  stopped at the limit of {summary['credit_limits'][at]:,} {summary['credit_names'][at]} credits")
    if summary["mode"] == "sample" and summary.get("projected_full_credits"):
        lines.append("  projected credits for the whole list: " + _credits(summary, "projected_full_credits"))
    if summary["mode"] == "sample":
        lines.append(f"  projected cost for the whole list: {_usd(summary['projected_full_cost_usd'])}")
    for column in summary["columns"]:
        lines.append(
            f"  {column['name']}: {column['ok']} filled, {column['empty']} empty, "
            f"{column['skipped']} skipped, {column['error']} error, {column['not_run']} not run "
            f"({column['fill_rate']:.0%} fill)"
            + (f". {column['truncated']} cut off at the token limit: raise max_tokens"
               if column.get("truncated") else "")
        )
        for err in column["top_errors"]:
            lines.append(f"      {err['count']}x {err['error']}")
        if column.get("flags"):
            lines.append("      flags: " + ", ".join(f"{f['flag']} {f['count']}" for f in column["flags"]))
    lines.append(f"  output: {summary['output_csv']}")
    return "\n".join(lines)


def cmd_types(args) -> int:
    registry = load_registry()
    payload = {name: {"doc": module.DOC, "default_workers": module.DEFAULT_WORKERS}
               for name, module in sorted(registry.items())}
    text = "\n\n".join(f"[{name}]\n{module.DOC.strip()}" for name, module in sorted(registry.items()))
    text += ("\n\nEvery column also takes: name (required), type (required), "
             "skip_if_empty (list of columns), skip_if_filled (list of columns: a waterfall's later steps), keep (false leaves it out of the output), "
             "workers, cache (false always recomputes).")
    _emit(args, payload, text)
    return 0


def cmd_providers(args) -> int:
    from . import providers as P
    if args.new:
        try:
            path = P.new_file(args.new, args.kind)
        except P.ProviderError as exc:
            return _fail(args, [str(exc)])
        _emit(args, {"path": str(path)}, f"Wrote {path}\nFill it in from the provider's API docs (docs/providers.md has the format), "
              f"put the key in ~/.listmason/.env, check it with `listmason providers {path.stem}`, and sample it on a few rows.")
        return 0
    wanted = [args.name.lower()] if args.name else P.names()
    payload: dict = {}
    problems: list[str] = []
    lines: list[str] = []
    for name in wanted:
        try:
            provider = P.load(name)
        except P.ProviderError as exc:
            return _fail(args, [str(exc)])
        problems += P.problems(provider)
        info = P.summary(provider)
        payload[name] = info
        tested = f"tested {info['tested']}" if info["tested"] else "from the docs, not tested"
        mine = "; yours" if info["source"] == "yours" else ""
        lines.append(f"{name}  {info['name']} ({', '.join(info['kinds'])}; {tested}; key {info['key_env']}{mine})")
        if args.name:
            lines.append(f"  docs: {info['docs']}")
            if info["billing"]:
                lines.append(f"  billing: {info['billing']}")
        for act, a in info["actions"].items():
            ins = ", ".join(a["inputs"] + [f"[{o}]" for o in a["optional"]])
            lines.append(f"  {act}({ins}) -> {', '.join(a['outputs'])}")
            if args.name:
                lines.append(f"      {a['doc']}")
    if problems:
        return _fail(args, problems)
    lines.append("")
    lines.append('Use one in a spec: type = "enrich", provider = "NAME", action = "ACTION", and each input by name.')
    lines.append(f"Your own provider files go in {P.user_dir()}; start one with `listmason providers --new NAME`.")
    _emit(args, payload, "\n".join(lines))
    return 0


def cmd_senders(args) -> int:
    from . import senders
    if args.new:
        try:
            path = senders.new_file(args.new)
        except senders.SendError as exc:
            return _fail(args, [str(exc)])
        _emit(args, {"path": str(path)}, f"Wrote {path}\nWrite its record, check, and send from the tool's API docs "
              "(listmason/senders/__init__.py says what each must do; apollo.py and instantly.py are complete ones), "
              f"add an account under [{path.stem}.NAME] in _send.toml, and plan a send with "
              f"`listmason send TABLE --to {path.stem}.NAME`: nothing is sent without --words.")
        return 0
    tools = {n: senders.info(m) for n, m in senders.registry().items()}
    broken = senders.broken()
    lines = []
    for n, t in tools.items():
        tested = f"tested {t['tested']}" if t["tested"] else "not tested"
        mine = "; yours" if t["source"] == "yours" else ""
        lines.append(f"{n}  {t['label']} ({t['campaign']}s of {t['contact']}s, by {t['id_field']}; {tested}{mine})")
        lines.append("  accounts in _send.toml: [" + n + ".NAME] with " + ", ".join(t["account_keys"]))
    for n, why in broken.items():
        lines.append(f"{n}  did not load: {why}")
    lines.append("")
    lines.append(f"Your own sending tools go in {senders.user_dir()}; start one with `listmason senders --new NAME`.")
    _emit(args, {"senders": tools, "broken": broken}, "\n".join(lines))
    return 1 if broken else 0


def cmd_check(args) -> int:
    state, code = _prepare(args, sample=False)
    if state is None:
        return code
    spec, table, registry, ctx = state
    estimate = specs.estimate(spec, len(table.rows), registry, ctx)
    sample = runner.find_sample(_out_root(args, spec), spec.hash, table.sha256)
    counted = sample is not None and credits.counted(sample, spec.columns, registry)
    limits = credits.plan(sample if counted else None, spec.columns, registry, len(table.rows), spec.credit_limits)
    payload = {
        "ok": True,
        "spec": spec.name,
        "spec_hash": spec.hash,
        "rows": len(table.rows),
        "columns": [c["name"] for c in spec.columns],
        "includes": sorted(spec.includes),
        "max_usd": spec.max_usd,
        "estimated_upper_bound_usd": round(estimate, 4),
        "credits": limits if counted else [{k: v for k, v in one.items() if k not in ("expected", "low")} for one in limits],
        "sampled": sample is not None,
        "review_required": spec.review_required,
        "review_verdict": review.verdict_for(Path(sample["_dir"])) if sample else None,
        "projected_full_cost_usd": sample.get("projected_full_cost_usd") if sample else None,
    }
    text = (f"{spec.name}: spec and list are fine.\n"
            f"  rows: {len(table.rows)}, columns: {', '.join(payload['columns'])}\n"
            + (f"  included files: {', '.join(payload['includes'])}\n" if spec.includes else "")
            +
            f"  cost cap: ${spec.max_usd:.2f}, rough upper bound for the whole list: {_usd(estimate)}\n"
            + "".join(f"  {one['name']} credits: "
                      + (f"about {one['expected']:,} expected, " if counted else "")
                      + (f"stops at {one['limit']:,}\n" if counted or one["own"] else "no limit until a sample projects one\n")
                      for one in limits)
            + (f"  sampled: yes, projected {_usd(sample['projected_full_cost_usd'])} for the whole list"
               if sample else "  sampled: not yet for this exact spec and list. Run `listmason sample` first."))
    _emit(args, payload, text)
    return 0


def _run(args, mode: str) -> int:
    state, code = _prepare(args, sample=(mode == "sample"))
    if state is None:
        return code
    spec, table, registry, ctx = state
    out_root = _out_root(args, spec)
    for flag in ("rows", "limit"):
        number = getattr(args, flag, None)
        if number is not None and number < 1:
            return _fail(args, [f"--{flag} must be at least 1"])
    only_rows = None
    if getattr(args, "only_rows", None):
        try:
            only_rows = sorted({int(part) for part in str(args.only_rows).split(",") if part.strip()})
        except ValueError:
            return _fail(args, ["--only-rows takes row numbers separated by commas, e.g. 4,23,57"])
        known = {table.line(i) for i in range(len(table.rows))}
        missing = [n for n in only_rows if n not in known]
        if missing or not only_rows:
            return _fail(args, [f"--only-rows names rows the list does not have: {', '.join(map(str, missing[:10]))}"
                                if missing else "--only-rows named no rows"])

    limits = None  # the table's own; a full run adds one for every other provider, from its sample
    if mode == "run" and not args.skip_sample:
        sample = runner.find_sample(out_root, spec.hash, table.sha256)
        if sample is None:
            return _fail(args, [
                "no sample has been run for this exact spec on this exact list. Run `listmason sample`, "
                "review the output with whoever owns the list, then run again. (--skip-sample overrides.)"])
        if spec.review_required and review.verdict_for(Path(sample["_dir"])) != "go":
            return _fail(args, [
                "this spec needs the sample reviewed first (sample.review = true), and no review of it "
                f"carries the verdict \"go\". Export it with `listmason review export {sample['_dir']}`, have "
                "the list owner review it, then `listmason review apply ... --verdict go` on their word."])
        if sample.get("failing_columns"):
            return _fail(args, [
                f"the sample failed on most rows in: {', '.join(sample['failing_columns'])}. "
                f"Fix the cause and sample again. Details: {sample['out_dir']}/summary.json"])
        if not credits.counted(sample, spec.columns, registry):
            return _fail(args, ["this sample was made before ListMason counted credits, so it cannot say how many the whole list "
                                "needs. Run `listmason sample` again: its remembered answers are free."])
        rows = len(table.rows) if args.limit is None else min(args.limit, len(table.rows))
        projected = sample["projected_full_cost_usd"] * rows / max(1, sample["rows_in_list"])
        if projected > spec.max_usd:
            return _fail(args, [
                f"the sample projects {_usd(projected)} for {rows} rows, above the ${spec.max_usd:.2f} cap. "
                "Raise budget.max_usd in the spec, or run fewer rows with --limit."])
        planned = credits.plan(sample, spec.columns, registry, rows, spec.credit_limits)
        low = [one for one in planned if one["low"]]
        if low:
            return _fail(args, [
                f"the sample projects {one['expected']:,} {one['name']} credits for {rows} rows, above the limit of "
                f"{one['limit']:,}. Raise {one['provider']} under [budget.credits] in the spec, or run fewer rows with --limit."
                for one in low])
        limits = {one["provider"]: one["limit"] for one in planned}

    cache = Cache(None if args.no_cache else env.home() / "cache.sqlite")
    refresh = {c.strip() for c in (args.refresh or "").split(",") if c.strip()}
    unknown = refresh - {c["name"] for c in spec.columns}
    if unknown:
        return _fail(args, [f"--refresh names unknown column(s): {', '.join(sorted(unknown))}"])
    try:
        summary = runner.execute(
            spec, table, registry, ctx, cache, mode=mode, out_root=out_root,
            limit=getattr(args, "limit", None), sample_rows=getattr(args, "rows", None),
            refresh=refresh, quiet=args.json, only_rows=only_rows, credit_limits=limits,
            # Every run writes the live file the app reads, so a person can watch an agent work.
            live=Path(args.live) if getattr(args, "live", None) else out_root / runner.LIVE_FILE,
            stop=out_root / runner.STOP_FILE, started_by="app" if getattr(args, "live", None) else "agent",
        )
    finally:
        cache.close()
    _emit(args, summary, _summary_text(summary))
    return {"stopped_at_cost_cap": 3, "failing": 4, "stopped": 5}.get(summary["status"], 0)


def cmd_sample(args) -> int:
    return _run(args, "sample")


def cmd_run(args) -> int:
    return _run(args, "run")


def cmd_review_export(args) -> int:
    def names(text):
        return [c.strip() for c in (text or "").split(",") if c.strip()]
    labels = {}
    for pair in args.label or []:
        column, sep, label = pair.partition("=")
        if not sep or not column.strip() or not label.strip():
            return _fail(args, [f'--label takes column=Heading, got "{pair}"'])
        labels[column.strip()] = label.strip()
    try:
        table = review.export(Path(args.run_dir), show=names(args.show), columns=names(args.columns),
                              labels=labels)
    except review.ReviewError as exc:
        return _fail(args, [str(exc)])
    _emit(args, table,
          f"Review table: {len(table['rows'])} rows, columns {', '.join(table['headers'])}\n"
          f"  file: {table['table_csv']}\n  {table['how_to_review']}")
    return 0


def _labels(args) -> dict | None:
    labels = {}
    for pair in args.label or []:
        column, sep, label = pair.partition("=")
        if not sep or not column.strip() or not label.strip():
            return None
        labels[column.strip()] = label.strip()
    return labels


def cmd_review_page(args) -> int:
    def names(text):
        return [c.strip() for c in (text or "").split(",") if c.strip()]
    labels = _labels(args)
    if labels is None:
        return _fail(args, ["--label takes column=Heading"])
    try:
        path = review_page.build(Path(args.run_dir), show=names(args.show), edit=names(args.edit), labels=labels)
    except review.ReviewError as exc:
        return _fail(args, [str(exc)])
    if args.open:
        import webbrowser
        webbrowser.open(path.resolve().as_uri())
    _emit(args, {"page": str(path)},
          f"Review page: {path}\n  Open it in a browser. \"Save decisions\" downloads a file for `listmason review apply`.")
    return 0


def cmd_review_apply(args) -> int:
    try:
        record = review.apply(Path(args.run_dir), args.file, verdict=args.verdict, reviewer=args.reviewer or "")
    except review.ReviewError as exc:
        return _fail(args, [str(exc)])
    lines = [f"Review recorded: {record['approved']} approved, {record['rejected']} rejected, "
             f"{record['undecided']} undecided, of {record['rows']} rows",
             f"  edits: {len(record['edits'])} cell(s). They replace those cells in every later run",
             f"  rejected cells blanked in later runs: {record['rejected_cells_blanked']}",
             f"  verdict: {record['verdict'] or 'none recorded (the full run is not cleared by this review)'}"]
    lines += [f"  note, row {n['row']}: {n['note']}" for n in record["notes"][:10]]
    _emit(args, record, "\n".join(lines))
    return 0


def cmd_show(args) -> int:
    run_dir = Path(args.run_dir)
    try:
        summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
        with (run_dir / "output.csv").open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
    except (OSError, ValueError) as exc:
        return _fail(args, [f"not a run folder: {run_dir} ({exc})"])
    headers = list(rows[0].keys()) if rows else []
    if args.columns:
        columns = [c.strip() for c in args.columns.split(",") if c.strip()]
        missing = [c for c in columns if c not in headers]
        if missing:
            return _fail(args, [f"no such column(s) in the output: {', '.join(missing)}"])
    else:
        # The first input column for orientation, then everything the run added.
        columns = headers[:1] + [c for c in summary.get("new_columns", []) if c in headers]
    shown = rows[: args.rows]
    if args.json:
        print(json.dumps({"summary": summary, "rows": [{c: r.get(c, "") for c in columns} for r in shown]},
                         indent=2, ensure_ascii=False))
        return 0

    def cell(text: str) -> str:
        text = " ".join((text or "").split()).replace("|", "\\|")
        return text if len(text) <= args.width else text[: args.width - 1] + "…"

    lines = [_summary_text(summary), "",
             "| " + " | ".join(columns) + " |",
             "|" + "|".join(" --- " for _ in columns) + "|"]
    lines += ["| " + " | ".join(cell(r.get(c, "")) for c in columns) + " |" for r in shown]
    if len(rows) > len(shown):
        lines.append(f"\n({len(rows) - len(shown)} more rows in {run_dir / 'output.csv'})")
    print("\n".join(lines))
    return 0


def _problems(args, func, *a, **kw):
    """Run a workspace action; its refusals come back as a problems list."""
    from . import app_server
    try:
        return func(*a, **kw), None
    except (app_server.NotFound, review.ReviewError, tables.TableError) as exc:
        return None, _fail(args, [str(exc)])


def cmd_tables(args) -> int:
    from . import app_server
    root = _root(args)
    ws = app_server.workspace(root)
    payload = {"root": str(root), "folders": [
        {**f, "tables": [{"name": t["name"], "spec": t["spec"], "list": t["list"], "runs": len(t["runs"]),
                          "latest_run": t["runs"][0]["id"] if t["runs"] else None}
                         for t in ws["tables"] if t["folder"] == f["name"]]}
        for f in ws["folders"]]}
    lines = [f"Tables in {root}"]
    for f in payload["folders"]:
        lines.append(f"\n{f['name'] or '(not in a folder)'}/" + ("  empty" if not f["tables"] else ""))
        for t in f["tables"]:
            lines.append(f"  {t['name']}: {t['runs']} run{'s' if t['runs'] != 1 else ''}"
                         f"{', latest ' + t['latest_run'] if t['latest_run'] else ', not run yet'} · list {t['list']}")
    _emit(args, payload, "\n".join(lines))
    return 0


def cmd_folder_new(args) -> int:
    from . import app_server
    made, code = _problems(args, app_server.create_folder, _root(args), args.name)
    if made is None:
        return code
    _emit(args, made, f"Folder made: {made['folder']}/")
    return 0


def cmd_table_new(args) -> int:
    from . import app_server
    source = Path(args.csv)
    if not source.is_file():
        return _fail(args, [f"no such file: {source}"])
    try:
        text = tables.text_of(source.read_bytes(), source.name)
    except tables.TableError as exc:
        return _fail(args, [str(exc)])
    made, code = _problems(args, app_server.create_table, _root(args), args.name, source.name, text, args.folder or "")
    if made is None:
        return code
    _emit(args, made, f"Table made: {made['table']} ({made['rows']} rows, columns {', '.join(made['headers'])})\n"
                      f"  spec: {made['spec']}\n  Add columns to the spec, then `listmason sample {made['table']}`.")
    return 0


def cmd_table_move(args) -> int:
    from . import app_server
    moved, code = _problems(args, app_server.move_table, _root(args), args.name, args.to)
    if moved is None:
        return code
    _emit(args, moved, f"Moved {moved['table']} to {moved['folder']}/ ({moved['spec']})")
    return 0


def cmd_go(args) -> int:
    from . import app_server
    root = _root(args)
    if not (args.words or "").strip():
        return _fail(args, ["--words must quote what the owner said; the go is theirs, never the agent's"])
    plan, code = _problems(args, app_server.full_plan, root, args.table)
    if plan is None:
        return code
    if not plan["sample"]:
        return _fail(args, [plan["reason"] or "no sample of this table as it stands"])
    record, code = _problems(args, app_server.record_go, root, args.table, plan["sample"]["run"],
                             args.reviewer or "", args.words.strip())
    if record is None:
        return code
    _emit(args, {**record, "table": args.table, "sample": plan["sample"]["run"], "projected_usd": plan["projected_usd"],
                 "max_usd": plan["max_usd"]},
          f"Go recorded on {args.table}'s sample {plan['sample']['run']}, from {record.get('reviewer')}: "
          f"\"{args.words.strip()}\"\n  projected ${plan['projected_usd']:.2f} for the whole list, cap ${plan['max_usd']:.2f}"
          + "".join(f"; about {one['expected']:,} {one['name']} credits, limit {one['limit']:,}" for one in plan["credits"]) + ". "
          f"Next: `listmason run {args.table}`.")
    return 0


def cmd_download(args) -> int:
    from . import app_server
    root = _root(args)
    ws = app_server.workspace(root)
    info = next((t for t in ws["tables"] if t["name"] == args.table), None)
    if info is None:
        return _fail(args, [f"no table {args.table!r} under {root}"])
    run = args.run
    if not run:
        full = [r for r in info["runs"] if r.get("mode") == "run"]
        if not full:
            return _fail(args, ["this table has no full run yet; pass --run to download a sample"])
        run = full[0]["id"]
    columns = [c.strip() for c in (args.columns or "").split(",") if c.strip()] or None
    result, code = _problems(args, app_server.export_csv, root, args.table, run, columns, args.filled or None,
                             not args.keep_rejected)
    if result is None:
        return code
    name, text, count = result
    out = Path(args.out) if args.out else Path(name)
    out.write_text(text, encoding="utf-8")
    _emit(args, {"file": str(out.resolve()), "rows": count, "run": run},
          f"{count} rows written to {out}")
    return 0


def _pairs(items: list[str] | None, many: bool) -> dict | None:
    out = {}
    for item in items or []:
        name, sep, value = item.partition("=")
        if not sep or not name.strip() or not value.strip():
            return None
        out[name.strip()] = [v.strip() for v in value.split(",") if v.strip()] if many else value.strip()
    return out


def cmd_cells_write(args) -> int:
    """Merge written cells into a table's written column, making the column if it is new."""
    import datetime as dt
    import re as _re
    from . import app_server, spec_edit
    from .columns import written
    root = _root(args)
    try:
        spec_path, list_path = app_server._table(root, args.table)
    except app_server.NotFound as exc:
        return _fail(args, [str(exc)])
    if not _re.match(r"^[a-z][a-z0-9_]*$", args.column):
        return _fail(args, ["a column name is lowercase letters, digits, and underscores, starting with a letter"])
    source = Path(args.source)
    if not source.is_file():
        return _fail(args, [f"no such file: {source}"])
    # Lines in: JSONL with key and value, or a CSV with key and value columns.
    entries = []
    if source.suffix.lower() == ".csv":
        with source.open(newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                entries.append({"key": row.get("key", ""), "value": row.get("value", ""),
                                **({"note": row["note"]} if row.get("note") else {})})
    else:
        for line in source.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    return _fail(args, [f"not a JSON line: {line[:80]}"])
    bad = [e for e in entries if not isinstance(e, dict) or not e.get("key") or "value" not in e]
    if bad:
        return _fail(args, [f"{len(bad)} line(s) without both key and value"])
    listed = tables.read(list_path)
    match_column = args.match or "email"
    if match_column not in listed.headers:
        return _fail(args, [f"the list has no column {match_column!r} to match keys against"])
    known = {written.norm(r.get(match_column, "")) for r in listed.rows}
    unknown = [e["key"] for e in entries if written.norm(e["key"]) not in known]
    if unknown:
        return _fail(args, [f"{len(unknown)} key(s) are not in the list's {match_column}, e.g. {', '.join(unknown[:3])}"])

    columns = {c.get("name"): c for c in spec_edit.columns(spec_path)}
    if args.column in columns and columns[args.column].get("type") != "written":
        return _fail(args, [f"{args.column} is a {columns[args.column].get('type')} column, not a written one"])
    relative = str((columns.get(args.column) or {}).get("from") or f"written/{args.column}.jsonl")
    target = spec_path.parent / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    with target.open("a", encoding="utf-8") as handle:
        for e in entries:
            handle.write(json.dumps({**e, "by": e.get("by") or args.by or "written", "at": e.get("at") or stamp},
                                    ensure_ascii=False) + "\n")
    made = False
    if args.column not in columns:
        try:
            spec_edit.apply(spec_path, list_path, args.table, "insert", column={
                "name": args.column, "type": "written", "from": relative, "match": "{{" + match_column + "}}"})
            made = True
        except spec_edit.EditError as exc:
            return _fail(args, exc.problems)
    total = len(written.read(target))
    _emit(args, {"table": args.table, "column": args.column, "written": len(entries), "rows_with_cells": total,
                 "file": str(target), "column_made": made},
          f"{len(entries)} cells written to {args.table}.{args.column} ({total} rows have one)"
          + (": the column is new, so run a sample to see it" if made else "; the next run shows them"))
    return 0


def cmd_send(args) -> int:
    from . import app_server
    root = _root(args)
    where, mapping = _pairs(args.where, True), _pairs(args.map, False)
    if where is None or mapping is None:
        return _fail(args, ["--where takes COLUMN=value,value and --map takes FIELD=COLUMN"])
    body = {"to": args.to or "", "campaign": args.campaign or "", "run": args.run or "",
            "variables": [v.strip() for v in (args.variables or "").split(",") if v.strip()],
            "where": where, "map": mapping, "skip_if_in_workspace": not args.allow_known}
    body = {k: v for k, v in body.items() if v not in ("", [], {})} | {"skip_if_in_workspace": not args.allow_known}
    plan, code = _problems(args, app_server.send_plan, root, args.table, body)
    if plan is None:
        return code
    target = plan["target"] or {}
    campaign = target.get("campaign") or {}
    lines = [f"{args.table}, run {plan['run']}: {plan['rows']} people"
             + (f" ({plan['without_email']} rows without an email left out)" if plan["without_email"] else "")
             + (f" ({plan['blanked']} left out: a check or a rejection blanked their text. Approve or rewrite a row to send it)"
                if plan["blanked"] else ""),
             "  only rows where: " + (", ".join(k + " is " + " or ".join(v) for k, v in plan["where"].items()) or "all"),
             f"  columns for the copy: {', '.join(plan['variables']) or 'none'}",
             f"  to: {target.get('workspace', {}).get('name', '?')} / {campaign.get('name', '?')} "
             f"({campaign.get('status_name', '?')})" if target else f"  to: not checked"]
    if plan["sent_before"]:
        lines.append(f"  sent from this run before: {len(plan['sent_before'])} time(s); people already there are skipped")
    if plan["problem"]:
        return _fail(args, [plan["problem"]])
    if not args.words:
        _emit(args, {**plan, "sent": False},
              "\n".join(lines) + "\n\nNothing sent. With the owner's word, run again with --words \"what they said\".")
        return 0
    sent, code = _problems(args, app_server.send_rows, root, args.table,
                           {**body, "confirm": True, "words": args.words.strip(), "reviewer": args.reviewer or ""})
    if sent is None:
        return code
    _emit(args, {**sent, "sent": True},
          "\n".join(lines) + f"\n\nSent to {plan['platform_name']}: {sent['summary']}.")
    return 0


def cmd_open(args) -> int:
    from . import app_server
    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"not a folder: {folder}", file=sys.stderr)
        return 2
    app_server.serve(folder, port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_app(args) -> int:
    from . import launch
    folder = Path(args.folder)
    no_terminal = os.name == "nt" and sys.stderr is None  # opened from the Windows shortcut
    if not folder.is_dir():
        if no_terminal:
            launch.tell(f"Your tables folder is not there any more:\n{folder}\n\nIf you moved it, run scripts/install-app-windows.py again.")
        print(f"not a folder: {folder}", file=sys.stderr)
        return 2
    try:
        note = launch.ensure(folder, open_browser=not args.no_browser)
    except OSError as exc:
        if no_terminal:
            launch.tell(f"ListMason could not start: {exc}")
        raise
    print(note)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="listmason", description="Headless table enrichment for agents.")
    parser.add_argument("--version", action="version", version=f"listmason {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p, with_list: bool = True):
        p.add_argument("--json", action="store_true", help="machine-readable output")
        if with_list:
            p.add_argument("spec", help="path to the spec (.toml), or a table's name under --root")
            p.add_argument("--csv", help="path to the list (default: the list the spec names)")
            p.add_argument("--root", help="the folder of tables (default: $LISTMASON_ROOT, or here)")
            p.add_argument("--out", help="where run folders go (default: runs/<spec name>/ beside the spec)")
            p.add_argument("--env-file", help="extra .env file with keys")

    p = sub.add_parser("types", help="list column types and their config keys")
    common(p, with_list=False)
    p.set_defaults(func=cmd_types)

    p = sub.add_parser("providers", help="data providers the enrich column can call, and their actions")
    p.add_argument("name", nargs="?", help="one provider, with its docs and each action explained")
    p.add_argument("--new", metavar="NAME", help="start a file for a provider of your own, in ~/.listmason/providers/")
    p.add_argument("--kind", default="data", choices=["data", "verify"], help="with --new: a data provider or a verifier")
    common(p, with_list=False)
    p.set_defaults(func=cmd_providers)

    p = sub.add_parser("senders", help="sending tools a run can go to, and starting one of your own")
    p.add_argument("--new", metavar="NAME", help="start a sending plug-in of your own, in ~/.listmason/senders/")
    common(p, with_list=False)
    p.set_defaults(func=cmd_senders)

    p = sub.add_parser("check", help="validate a spec against a list without running anything")
    common(p)
    p.set_defaults(func=cmd_check)

    for name, func, text in (("sample", cmd_sample, "run a small, evenly spread sample"),
                             ("run", cmd_run, "run the list")):
        p = sub.add_parser(name, help=text)
        common(p)
        p.add_argument("--refresh", help="comma-separated columns to recompute, ignoring the cache")
        p.add_argument("--no-cache", action="store_true", help="neither read nor write the cache")
        p.add_argument("--live", help="write each cell to this file as it finishes, instead of the table's own live file (for the app)")
        if name == "sample":
            p.add_argument("-n", "--rows", type=int, help="sample size (default: sample.rows in the spec, 25)")
            p.add_argument("--only-rows", help="run just these rows, by the row numbers the output shows, e.g. 4,23,57. "
                                               "With --refresh COLUMN it asks those cells again. It does not count as "
                                               "the sample a full run needs")
        else:
            p.add_argument("--limit", type=int, help="only the first N rows")
            p.add_argument("--skip-sample", action="store_true",
                           help="run without a prior sample of this exact spec")
        p.set_defaults(func=func)

    p = sub.add_parser("review", help="take a run out for human review and bring the result back")
    review_sub = p.add_subparsers(dest="review_command", required=True)
    q = review_sub.add_parser("export", help="write a review table for a run")
    common(q, with_list=False)
    q.add_argument("run_dir")
    q.add_argument("--show", help="comma-separated input columns to show beside the results, e.g. company,website")
    q.add_argument("--columns", help="comma-separated produced columns to review (default: all the run added)")
    q.add_argument("--label", action="append", metavar="COLUMN=HEADING",
                   help="show a column under a plain heading, e.g. --label opener_flags='Why it was blanked'. Repeatable")
    q.set_defaults(func=cmd_review_export)
    q = review_sub.add_parser("page", help="write one HTML file for reading the run and deciding on it")
    common(q, with_list=False)
    q.add_argument("run_dir")
    q.add_argument("--show", help="comma-separated input columns to show with each row, e.g. company,website")
    q.add_argument("--edit", help="comma-separated produced columns the reviewer can edit (default: the last one kept)")
    q.add_argument("--label", action="append", metavar="COLUMN=HEADING", help="a plain name for a step or column. Repeatable")
    q.add_argument("--open", action="store_true", help="open the page in the default browser")
    q.set_defaults(func=cmd_review_page)
    q = review_sub.add_parser("apply", help="record a reviewed table and make its edits and rejections stick")
    common(q, with_list=False)
    q.add_argument("run_dir")
    q.add_argument("file", help="the reviewed table (.csv, or .json with headers and rows)")
    q.add_argument("--verdict", choices=["go", "stop"],
                   help="the list owner's word on the full run. Pass it only when they have said it")
    q.add_argument("--reviewer", help="who reviewed, for the record")
    q.set_defaults(func=cmd_review_apply)

    p = sub.add_parser("tables", help="every folder and the tables in it")
    common(p, with_list=False)
    p.add_argument("--root", help="the folder of tables (default: $LISTMASON_ROOT, or here)")
    p.set_defaults(func=cmd_tables)

    p = sub.add_parser("folder", help="folders for tables")
    folder_sub = p.add_subparsers(dest="folder_command", required=True)
    q = folder_sub.add_parser("new", help="a new, empty folder")
    common(q, with_list=False)
    q.add_argument("name")
    q.add_argument("--root", help="the folder of tables (default: $LISTMASON_ROOT, or here)")
    q.set_defaults(func=cmd_folder_new)

    p = sub.add_parser("table", help="make and file tables")
    table_sub = p.add_subparsers(dest="table_command", required=True)
    q = table_sub.add_parser("new", help="a new table from a list, with no columns yet")
    common(q, with_list=False)
    q.add_argument("name")
    q.add_argument("--csv", required=True, help="the list; it is copied into the table's folder")
    q.add_argument("--folder", help="the folder to make it in (default: the top folder)")
    q.add_argument("--root", help="the folder of tables (default: $LISTMASON_ROOT, or here)")
    q.set_defaults(func=cmd_table_new)
    q = table_sub.add_parser("move", help="a table, with its list and runs, into another folder")
    common(q, with_list=False)
    q.add_argument("name")
    q.add_argument("--to", required=True, help="the folder to move it to")
    q.add_argument("--root", help="the folder of tables (default: $LISTMASON_ROOT, or here)")
    q.set_defaults(func=cmd_table_move)

    p = sub.add_parser("go", help="record the owner's go on a table's sample, in their own words")
    common(p, with_list=False)
    p.add_argument("table")
    p.add_argument("--words", required=True, help="what the owner said, quoted; kept on the record")
    p.add_argument("--reviewer", help="who gave it (default: this machine's user)")
    p.add_argument("--root", help="the folder of tables (default: $LISTMASON_ROOT, or here)")
    p.set_defaults(func=cmd_go)

    p = sub.add_parser("download", help="a run's results as a CSV, as the review left them")
    common(p, with_list=False)
    p.add_argument("table")
    p.add_argument("--run", help="which run (default: the latest full run)")
    p.add_argument("--out", help="where to write it (default: TABLE-RUN.csv here)")
    p.add_argument("--columns", help="comma-separated columns, in order (default: all)")
    p.add_argument("--filled", help="only rows where this column has a value")
    p.add_argument("--keep-rejected", action="store_true", help="keep rejected rows, with their signed-off text blank")
    p.add_argument("--root", help="the folder of tables (default: $LISTMASON_ROOT, or here)")
    p.set_defaults(func=cmd_download)

    p = sub.add_parser("cells", help="cells written outside a run")
    cells_sub = p.add_subparsers(dest="cells_command", required=True)
    q = cells_sub.add_parser("write", help="merge written cells into a column, making it if new")
    common(q, with_list=False)
    q.add_argument("table")
    q.add_argument("column")
    q.add_argument("--from", dest="source", required=True, help="JSONL lines {key, value, by?, note?, fields?}, or a CSV with key and value")
    q.add_argument("--by", help="who wrote them, shown as the cells' source, e.g. 'subagent (Opus 5.5)'")
    q.add_argument("--match", help="the list column the keys are (default: email)")
    q.add_argument("--root", help="the folder of tables (default: $LISTMASON_ROOT, or here)")
    q.set_defaults(func=cmd_cells_write)

    p = sub.add_parser("send", help="send a run's rows to a sequence or campaign: Apollo, Instantly, lemlist, or any sending plug-in (a plan, unless the owner's words are given)")
    common(p, with_list=False)
    p.add_argument("table")
    p.add_argument("--to", help="where to send, as named in _send.toml beside the tables: TOOL.NAME, e.g. apollo.acme")
    p.add_argument("--campaign", "--sequence", dest="campaign", help="the sequence's or campaign's id in the tool")
    p.add_argument("--run", help="which run (default: the latest full run)")
    p.add_argument("--variables", help="comma-separated columns sent for the copy: Apollo contact fields of the same name, or Instantly and lemlist custom variables")
    p.add_argument("--map", action="append", metavar="FIELD=COLUMN", help="a lead field from another column, e.g. company_name=company_clean")
    p.add_argument("--where", action="append", metavar="COLUMN=v1,v2", help="only rows where the column is one of these (default: an email check's safe)")
    p.add_argument("--allow-known", action="store_true", help="also send people already somewhere in the workspace, where the tool skips them by default (Instantly, lemlist)")
    p.add_argument("--words", help="the owner's words saying to send; without them nothing is sent")
    p.add_argument("--reviewer", help="who gave the word (default: this machine's user)")
    p.add_argument("--root", help="the folder of tables (default: $LISTMASON_ROOT, or here)")
    p.set_defaults(func=cmd_send)

    p = sub.add_parser("open", help="open the table app for a folder of specs and runs (127.0.0.1 only)")
    p.add_argument("folder", nargs="?", default=".", help="the folder with the specs (default: here)")
    p.add_argument("--port", type=int, default=0, help="port to listen on (default: 8765, or the next free one)")
    p.add_argument("--no-browser", action="store_true", help="print the address instead of opening it")
    p.set_defaults(func=cmd_open)

    p = sub.add_parser("app", help="open the table app, keeping its server running in the background (port 8765)")
    p.add_argument("folder", nargs="?", default=".", help="the folder with the specs (default: here)")
    p.add_argument("--no-browser", action="store_true", help="make sure the server runs, but open nothing")
    p.set_defaults(func=cmd_app)

    p = sub.add_parser("show", help="summary and preview of a finished run")
    common(p, with_list=False)
    p.add_argument("run_dir")
    p.add_argument("--rows", type=int, default=25)
    p.add_argument("--columns", help="comma-separated columns to show (default: the new ones)")
    p.add_argument("--width", type=int, default=90, help="characters per cell before truncating")
    p.set_defaults(func=cmd_show)

    args = parser.parse_args(argv)
    # Windows gives output an agent reads an older encoding, which cannot write every name.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        return args.func(args)
    except Exception as exc:  # an agent needs a problems list, never a traceback
        if os.environ.get("LISTMASON_DEBUG"):
            raise
        shut_out = env.blocked(exc)
        if shut_out:
            return _fail(args, [shut_out])
        return _fail(args, [f"internal error ({type(exc).__name__}): {exc}. Set LISTMASON_DEBUG=1 for the traceback."])


if __name__ == "__main__":
    sys.exit(main())
