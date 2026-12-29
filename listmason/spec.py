"""The spec: one TOML file that describes a job.

    name = "company-research"
    key = "email"                # optional: the column that identifies a row

    [budget]
    max_usd = 2.00               # the run stops before spending more than this
    [budget.credits]             # optional: a limit of its own per provider paid by the credit.
    fullenrich = 500             # Without one, a full run stops a fifth above what its sample projects

    [sample]
    rows = 25
    review = true                # the full run waits for the owner's recorded "go"

    [[column]]
    name = "site"
    type = "fetch"
    url = "{{website}}"
    keep = false                 # used by later columns, left out of the output

    [[column]]
    name = "what_they_sell"
    type = "ai"
    skip_if_empty = ["site"]
    system = "{{file:rules.md}}"     # long text lives in its own file
    prompt = "..."

``{{file:path}}`` is replaced when the spec is loaded, with the file's text
exactly as written. The path is relative to the spec. Nothing inside the file
is treated as a template, so a brief full of ``{{first_name}}`` merge tags and
JSON examples goes to the model as it stands.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .columns.base import Context
from .table import Table, dedupe as _dedupe
from .template import ENV_PREFIX, Resolver, normalise, references, strings, strip_templates

DEFAULT_MAX_USD = 1.00
# A prompt file, not a data file: anything larger is almost certainly a mistake.
MAX_INCLUDE_CHARS = 200_000
_FILE = re.compile(r"(?<!\\)\{\{\s*file:\s*([^{}|]+?)\s*\}\}")
DEFAULT_SAMPLE_ROWS = 25
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


# One pair of braces around a single word: caught only when the word is a real
# column, so JSON examples in a prompt are left alone.
_SINGLE = re.compile(r"(?<!\{)\{([^{}|\n]{1,60})\}(?!\})")


def _near(rest: str) -> str:
    at = max(rest.find("{{"), rest.find("}}"))
    return " ".join(rest[max(0, at - 20): at + 22].split())


class SpecError(Exception):
    pass


@dataclass
class Spec:
    path: Path
    name: str
    key: str | None
    max_usd: float
    sample_rows: int
    pricing: dict
    # True: `run` refuses until a review of the sample carries the verdict "go".
    review_required: bool = False
    columns: list[dict] = field(default_factory=list)
    # Files pulled in with {{file:...}}: path as written -> sha256 of its text.
    includes: dict[str, str] = field(default_factory=dict)
    # Columns that make a row a duplicate of an earlier one; repeats are left out.
    dedupe: list[str] = field(default_factory=list)
    # The table's own limits on credits, by provider: {"fullenrich": 500}.
    credit_limits: dict[str, float] = field(default_factory=dict)

    @property
    def hash(self) -> str:
        """Changes whenever a column or the key changes, so a sample only
        vouches for the exact spec it ran. Included files are already part of
        the columns, so editing a prompt file changes the hash too."""
        # batch = true changes how a full run sends a column, not what it asks, so a
        # sample's go still counts after it is turned on (like the cost cap).
        columns = [{k: v for k, v in c.items() if k != "batch"} if isinstance(c, dict) else c for c in self.columns]
        parts = [self.key, columns] + ([{"dedupe": self.dedupe}] if self.dedupe else [])
        blob = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def shipped_pricing() -> dict:
    path = Path(__file__).with_name("pricing.toml")
    if not path.is_file():
        return {}
    with path.open("rb") as handle:
        return dict(tomllib.load(handle).get("models", {}))


def _include(obj, base: Path, includes: dict[str, str], problems: list[str]):
    """Copy of ``obj`` with every {{file:path}} replaced by that file's text.

    The text goes in with its braces escaped, which is what makes it literal:
    the renderer later turns each escaped brace back into a plain one and never
    reads the file's contents as templates.
    """
    if isinstance(obj, str):
        def replace(match: re.Match) -> str:
            written = match.group(1).strip()
            target = Path(written).expanduser()
            target = target if target.is_absolute() else base / target
            try:
                text = target.read_text(encoding="utf-8")
            except FileNotFoundError:
                problems.append(f"{{{{file:{written}}}}}: no such file ({target})")
                return ""
            except UnicodeDecodeError:
                problems.append(f"{{{{file:{written}}}}}: not a UTF-8 text file")
                return ""
            except OSError as exc:
                if target.is_dir():  # Windows calls reading a folder a denied permission
                    problems.append(f"{{{{file:{written}}}}}: that is a folder, not a file")
                    return ""
                problems.append(f"{{{{file:{written}}}}}: cannot be read ({exc.strerror or exc})")
                return ""
            if len(text) > MAX_INCLUDE_CHARS:
                problems.append(f"{{{{file:{written}}}}}: {len(text):,} characters, over the "
                                f"{MAX_INCLUDE_CHARS:,} limit for an included file")
                return ""
            includes[written] = hashlib.sha256(text.encode("utf-8")).hexdigest()
            return text.rstrip("\n").replace("{", "\\{").replace("}", "\\}")
        return _FILE.sub(replace, obj)
    if isinstance(obj, dict):
        return {key: _include(value, base, includes, problems) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_include(value, base, includes, problems) for value in obj]
    return obj


def load(path: Path) -> Spec:
    if not path.is_file():
        raise SpecError(f"spec not found: {path}")
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise SpecError(f"{path.name} is not valid TOML: {exc}") from exc

    columns = data.get("column", [])
    if not isinstance(columns, list) or not columns or not all(isinstance(c, dict) for c in columns):
        raise SpecError(f"{path.name} needs at least one [[column]] table")

    budget = data.get("budget", {})
    sample = data.get("sample", {})
    try:
        max_usd = float(budget.get("max_usd", DEFAULT_MAX_USD))
        sample_rows = int(sample.get("rows", DEFAULT_SAMPLE_ROWS))
    except (TypeError, ValueError, AttributeError) as exc:
        raise SpecError(f"budget.max_usd and sample.rows must be numbers: {exc}") from exc
    if max_usd < 0 or sample_rows < 1:
        raise SpecError("budget.max_usd cannot be negative and sample.rows must be at least 1")
    limits = budget.get("credits", {})
    if not isinstance(limits, dict) or any(isinstance(n, bool) or not isinstance(n, (int, float)) or not 0 <= n < float("inf")
                                           for n in limits.values()):
        raise SpecError("[budget.credits] must be a number of credits per provider, e.g. fullenrich = 500")
    if not isinstance(sample.get("review", False), bool):
        raise SpecError("sample.review must be true or false")

    includes: dict[str, str] = {}
    problems: list[str] = []
    columns = _include(columns, path.resolve().parent, includes, problems)
    if problems:
        raise SpecError("; ".join(problems))
    for column in columns:
        # A provider file is part of what an enrich column asks, like an
        # included prompt file: editing it needs a new sample and misses the cache.
        if column.get("type") == "enrich" and column.get("provider") and column.get("action"):
            from . import providers
            column["_provider_sha"] = providers.fingerprint(str(column["provider"]), str(column["action"]))
        elif column.get("type") == "waterfall" and isinstance(column.get("steps"), list):
            from . import providers
            uses = [s if isinstance(s, str) else (s or {}).get("use", "") for s in column["steps"]]
            column["_provider_sha"] = ",".join(providers.fingerprint(str(u).partition(".")[0], "") for u in uses)

    pricing = shipped_pricing()
    extra = data.get("pricing", {})
    if not isinstance(extra, dict) or not all(isinstance(v, dict) for v in extra.values()):
        raise SpecError('[pricing] must be tables like: [pricing."model-id"] with input and output prices')
    pricing.update(extra)
    key = data.get("key")
    dedupe = data.get("dedupe", [])
    if isinstance(dedupe, str):
        dedupe = [dedupe]
    if not isinstance(dedupe, list) or not all(isinstance(c, str) and c.strip() for c in dedupe):
        raise SpecError('dedupe must be a column name or a list of them, e.g. dedupe = ["email"]')
    return Spec(
        dedupe=[c.strip() for c in dedupe],
        path=path,
        name=str(data.get("name") or path.stem),
        key=str(key) if key else None,
        max_usd=max_usd,
        credit_limits={str(p).lower(): n for p, n in limits.items()},
        sample_rows=sample_rows,
        pricing=pricing,
        review_required=bool(sample.get("review", False)),
        columns=columns,
        includes=includes,
    )


def output_names(column: dict, module=None) -> list[str]:
    """The column's own name plus one per field: "<name>_<field>". Fields come
    from the spec (``fields = [...]``) and from the type itself (``FIELDS``)."""
    names = [column["name"]]
    fields = column.get("fields")
    for fixed in getattr(module, "FIELDS", ()):
        names.append(f"{column['name']}_{fixed}")
    dynamic = getattr(module, "field_names", None)
    if dynamic is not None:
        names += [f"{column['name']}_{f}" for f in dynamic(column)]
    elif isinstance(fields, dict):
        names += [f"{column['name']}_{f}" for f in fields]
    elif isinstance(fields, list):
        names += [f"{column['name']}_{f}" for f in fields if isinstance(f, str)]
    chosen = column.get("outputs")
    if isinstance(chosen, list):
        # Only the fields picked as columns; the rest stay in each cell's record.
        names = names[:1] + [n for n in names[1:] if n[len(column["name"]) + 1:] in chosen]
    return names


def field_choices(column: dict, module=None) -> list[str]:
    """Every field a column can write, whatever its `outputs` picks."""
    return [n[len(column["name"]) + 1:] for n in output_names({**column, "outputs": None}, module)[1:]]


def check(spec: Spec, table: Table, registry: dict, ctx: Context) -> list[str]:
    """Every problem that would make a run wrong, found without running anything."""
    problems: list[str] = []
    resolver = Resolver(table.headers)
    taken = {normalise(h) for h in table.headers}

    from . import credits
    for provider in spec.credit_limits:
        if not credits.known(provider):  # a misspelt one would limit nothing
            problems.append(f"[budget.credits] names '{provider}', which is no provider. `listmason providers` lists them")
    if spec.key and resolver.resolve(spec.key) is None:
        problems.append(f"key column '{spec.key}' is not in the list. Headers: {', '.join(table.headers)}")
    for name in spec.dedupe:
        if resolver.resolve(name) is None:
            problems.append(f"dedupe column '{name}' is not in the list. Headers: {', '.join(table.headers)}")

    for index, column in enumerate(spec.columns, start=1):
        name = column.get("name")
        label = f"column {index}" + (f" ({name})" if name else "")
        if not isinstance(name, str) or not _NAME.match(name):
            problems.append(f"{label}: 'name' must be lowercase letters, digits, and underscores, starting with a letter")
            continue
        module = registry.get(column.get("type"))
        if module is None:
            problems.append(f"{label}: unknown type '{column.get('type')}'. Known types: {', '.join(sorted(registry))}")
            continue

        for out in output_names(column, module):
            if normalise(out) in taken:
                problems.append(f"{label}: output '{out}' collides with a list header or an earlier column")
            taken.add(normalise(out))

        for text in strings(column):
            rest = strip_templates(text)
            if "{{" in rest or "}}" in rest:
                problems.append(f"{label}: unbalanced template braces near '{_near(rest)}'. Templates are {{{{column}}}}")
            for single in _SINGLE.findall(rest):
                if resolver.resolve(single.strip()) is not None:
                    problems.append(f"{label}: '{{{single}}}' looks like a template but has single braces. "
                                    f"Write {{{{{single.strip()}}}}}")

        for alternatives in references(column):
            usable = False
            for ref in alternatives:
                if ref.startswith(ENV_PREFIX):
                    if ctx.env.get(ref[len(ENV_PREFIX):]):
                        usable = True
                    elif len(alternatives) == 1:
                        problems.append(f"{label}: {{{{{ref}}}}} is not set in the environment or a .env file")
                        usable = True  # already reported
                elif resolver.resolve(ref) is not None:
                    usable = True
            if not usable:
                written = "|".join(alternatives)
                problems.append(
                    f"{label}: {{{{{written}}}}} matches no list header or earlier column. "
                    f"Available: {', '.join(resolver.names)}"
                )

        for skip_key in ("skip_if_empty", "skip_if_filled"):
            skip = column.get(skip_key, [])
            if not isinstance(skip, list) or not all(isinstance(s, str) for s in skip):
                problems.append(f"{label}: {skip_key} must be a list of column names")
            else:
                for ref in skip:
                    if resolver.resolve(ref) is None:
                        problems.append(f"{label}: {skip_key} names '{ref}', which is not a header or earlier column")

        only_if = column.get("only_if", {})
        if not isinstance(only_if, dict):
            problems.append(f'{label}: only_if must be a table, e.g. only_if = {{ email_check = "safe" }}')
        else:
            for ref, allowed in only_if.items():
                if resolver.resolve(ref) is None:
                    problems.append(f"{label}: only_if names '{ref}', which is not a header or earlier column")
                values = [allowed] if isinstance(allowed, str) else allowed
                if not isinstance(values, list) or not values or not all(isinstance(v, str) for v in values):
                    problems.append(f"{label}: only_if.{ref} must be a value or a list of values")

        chosen = column.get("outputs")
        if chosen is not None:
            if not isinstance(chosen, list) or not all(isinstance(c, str) for c in chosen):
                problems.append(f"{label}: outputs must be a list of field names")
            else:
                known = field_choices(column, module)
                for c in chosen:
                    if c not in known:
                        problems.append(f"{label}: outputs names '{c}', which this column does not write. "
                                        f"It writes: {', '.join(known) or 'no fields'}")

        days = column.get("cache_days")
        if days is not None and (isinstance(days, bool) or not isinstance(days, (int, float)) or days <= 0):
            problems.append(f"{label}: cache_days must be a number above 0")

        workers = column.get("workers", 1)
        if not isinstance(workers, int) or isinstance(workers, bool) or not 1 <= workers <= 32:
            problems.append(f"{label}: workers must be a whole number from 1 to 32")

        try:
            problems += [f"{label}: {p}" for p in module.validate(column, ctx)]
        except Exception as exc:  # a column type's bug must not hide the other problems
            problems.append(f"{label}: validate() crashed: {type(exc).__name__}: {exc}")

        for out in output_names(column, module):
            resolver.add(out)
    return problems


def estimate(spec: Spec, n_rows: int, registry: dict, ctx: Context) -> float:
    total = 0.0
    for column in spec.columns:
        module = registry.get(column.get("type"))
        if module is not None:
            try:
                total += float(module.estimate(column, n_rows, ctx))
            except Exception:
                pass
    return total


def rows_to_run(spec: Spec, table: Table) -> Table:
    """The list as the spec runs it: rows repeating an earlier one in the spec's
    dedupe columns left out, each kept row with its line in the file."""
    if not spec.dedupe:
        return table
    resolver = Resolver(table.headers)
    return _dedupe(table, [resolver.resolve(c) or c for c in spec.dedupe])
