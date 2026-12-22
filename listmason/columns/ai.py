"""The ``ai`` column type: one prompt per row to a language model.

Anthropic (Claude) is the primary provider, OpenAI (or any OpenAI-compatible
endpoint via ``base_url``) the secondary one. See ``DOC`` for the config keys.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import threading
import time
from typing import Any

from listmason import env
from listmason.columns.base import RESERVED_KEYS, Context, Result

TYPE = "ai"
DEFAULT_WORKERS = 5
# With `fields`, the cell value is the first field, so the runner writes only the fields.
VALUE_IS_FIRST_FIELD = True

DOC = """\
prompt       (required) user message; templates like {{company}} are filled per row
system       optional system prompt; a long one (about 512+ tokens) is prompt-cached
provider     "anthropic" (default) or "openai"
base_url     optional, openai only: an OpenAI-compatible endpoint (OpenRouter, a Gemini or local server)
key          optional: this column's own key, written as "{{env.NAME}}" so the key itself stays in .env.
             Lets two OpenAI-compatible services sit side by side. Default: ANTHROPIC_API_KEY or OPENAI_API_KEY
model        default claude-haiku-5-5 (anthropic) or gpt-4.1-mini (openai); must have a price
max_tokens   default 300: the budget for the ANSWER. When the model may think, a thinking allowance is added on top in the request (and in the estimate)
thinking     anthropic only, default false: thinking is turned off where the model allows it; on models where it cannot be turned off (Opus 5.6 and 5.5, Sonnet 5.6, Fable, Mythos) it runs at low effort inside the allowance. true turns adaptive thinking on
effort       anthropic: low (default) | medium | high | xhigh | max; sent only to models that take it. With thinking off, high is the most allowed.
             openai: minimal | low | medium | high, sent as reasoning_effort, for reasoning models only (gpt-6, gpt-5, and the o series)
temperature  optional; only sent when set; most current Claude models reject it
fields       optional list, e.g. ["signal", "evidence"]: model returns a JSON object with these keys; written as <column>_<field>; the cell value is the first field
skip_token   default "SKIP": an answer (or first field) equal to it, ignoring case, quotes, and full stops, becomes an empty cell. Tell the model to answer SKIP instead of explaining
strip        default true: trim whitespace and one layer of wrapping quotes
retries      default 3: retries on rate limits, overload, timeouts, connection errors, 5xx
web          anthropic only: "fallback" lets the model read the web itself (Claude's web fetch and web
             search tools) on rows where web_when_empty comes out empty, such as a site that could not be
             read; "always" does it on every row; default off. Web search is $0.01 a search on top of tokens
web_when_empty  for "fallback": the text whose emptiness means "go and read the web", e.g. "{{site}}"
web_url      where to start reading, e.g. "{{company_website|company_domain}}"
web_max_uses default 3: at most this many searches and this many page reads per row
batch        anthropic only, default false: on a full run, the column's uncached cells (at least 20)
             go to Anthropic's Message Batches API at half price, and the run waits for them
             (most finish within the hour, at most 24 hours). Samples always run at once.
             Not part of the spec's hash: a sample's go still counts after it is turned on
keys         ANTHROPIC_API_KEY or OPENAI_API_KEY from the environment or .env
"""

DEFAULT_MODELS = {"anthropic": "claude-haiku-5-5", "openai": "gpt-4.1-mini"}
KEY_NAMES = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
CONFIG_KEYS = {
    "prompt", "system", "provider", "base_url", "model", "max_tokens", "effort", "thinking",
    "temperature", "fields", "skip_token", "strip", "retries", "key", "batch",
    "web", "web_when_empty", "web_url", "web_max_uses",
}
# Claude's server-side web tools. The basic versions, which every current model takes.
WEB_TOOLS = ("web_search_20250305", "web_fetch_20250910")
WEB_SEARCH_USD = 0.01   # $10 per 1,000 searches; page reads cost only their tokens
WEB_FALLBACK_SHARE = 0.2
WEB_EXTRA_TOKENS = 512  # more room for an answer written after reading
WEB_NOTE = ("\n\nThe website text above could not be read for this company, so read the web yourself with your "
            "tools. Start at {url}. If that page does not say what the company sells, search for the company by "
            "name. Read no more than three pages. When you are done, write a line that is only ANSWER: and put the "
            "answer asked for above after it, exactly as asked. Nothing after the answer.")
WEB_MARK = "ANSWER:"
OPENAI_EFFORT = ("minimal", "low", "medium", "high")
# OpenAI models that reason, and so take reasoning_effort.
_OPENAI_REASONING = ("gpt-6", "gpt-5", "o1", "o3", "o4")
_ENV_KEY = re.compile(r"^\{\{\s*env\.([A-Za-z0-9_]+)\s*\}\}$")
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

# Backoff between retries: BACKOFF_BASE * 2**attempt, capped, plus jitter.
# Module constants so tests can shrink them.
# Anthropic's Message Batches API: half price, results within 24 hours.
BATCH_MIN = 20              # fewer uncached cells than this run at once instead
BATCH_DISCOUNT = 0.5
BATCH_CHUNK = 10_000        # requests per batch, well under the 100,000 limit
BATCH_POLL_FIRST = 10.0     # seconds before the first look, growing to
BATCH_POLL_MAX = 60.0
BATCH_GIVE_UP = 24 * 3600 + 900

BACKOFF_BASE = 1.0
BACKOFF_MAX = 30.0
REQUEST_TIMEOUT = 60.0
# Extra request tokens for thinking, added on top of the answer budget
# (max_tokens) whenever the model may think.
THINKING_ALLOWANCE = 1024

# --- Model capability tables (from the claude-api skill, 2026-11) ----------
# Matched by prefix, so "claude-opus-4-6" also covers dated variants.

# Models that accept output_config.effort. Haiku 4.5 and Sonnet 4.5 reject it.
_EFFORT_MODELS = (
    "claude-fable", "claude-mythos", "claude-opus-5", "claude-opus-4-8",
    "claude-opus-4-7", "claude-opus-4-6", "claude-opus-4-5", "claude-sonnet-5",
    "claude-sonnet-4-6", "claude-haiku-5",
)
# Models that support JSON outputs (output_config.format). Note the skill's
# list leaves out Opus 4.6 / 4.7 and Sonnet 4.6; those fall back to prompting.
_STRUCTURED_MODELS = (
    "claude-fable", "claude-mythos", "claude-opus-5", "claude-opus-4-8",
    "claude-opus-4-5", "claude-opus-4-1", "claude-sonnet-5", "claude-haiku-5",
    "claude-haiku-4-5",
)
# Models that still accept temperature. Every newer Claude model returns a
# 400 for it (Haiku 5.5 only takes the default of 1).
_SAMPLING_MODELS = (
    "claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5", "claude-sonnet-4-5",
    "claude-opus-4-5", "claude-opus-4-1", "claude-opus-4-0", "claude-sonnet-4-0",
    "claude-3",
)
# Minimum cacheable prompt prefix, in tokens. Shorter prefixes silently don't cache.
_CACHE_MIN_TOKENS = (
    (("claude-opus-4-6", "claude-opus-4-5", "claude-haiku-4-5"), 4096),
    (("claude-opus-4-7", "claude-3-5-haiku"), 2048),
    (("claude-sonnet-5-6", "claude-sonnet-5-5"), 512),  # before the dated Sonnet 5 ids below
    (("claude-opus-4-8", "claude-sonnet-5-", "claude-sonnet-4"), 1024),
)
_CACHE_MIN_DEFAULT = 512  # Opus 5.6 / 5.5 / 5, Fable, Mythos, Haiku 5.5

# How each model family turns thinking off (claude-api skill, thinking table):
#   "disabled"      {"type": "disabled"} accepted (Haiku 5.5, Opus 5 and Sonnet 5
#                   only at effort high or below; Opus 4.8 / 4.7 at any effort)
#   "between_tools" Sonnet 5.5: "disabled" is a 400, {"type": "between_tools"}
#                   turns it off, only at effort high or below
#   "default_off"   no thinking unless the request asks (Opus / Sonnet 4.6,
#                   Haiku 4.5, older): send nothing
#   "always_on"     cannot be turned off, "disabled" is a 400 (Opus 5.6 and
#                   5.5, Sonnet 5.6, Fable, Mythos): keep effort low and add THINKING_ALLOWANCE
# Unknown models are treated as "always_on": the safe side for the budget.
_THINKING_OFF = (
    (("claude-sonnet-5-5",), "between_tools"),
    (("claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6", "claude-fable", "claude-mythos"), "always_on"),
    (("claude-haiku-5", "claude-sonnet-5", "claude-opus-5", "claude-opus-4-8", "claude-opus-4-7"), "disabled"),
    (("claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5", "claude-sonnet-4-5",
      "claude-opus-4-5", "claude-opus-4-1", "claude-opus-4-0", "claude-sonnet-4-0", "claude-3"), "default_off"),
)
# Models where thinking = true can be sent as {"type": "adaptive"}.
_ADAPTIVE_MODELS = _EFFORT_MODELS


def _thinking_mode(model: str) -> str:
    for prefixes, mode in _THINKING_OFF:
        if _matches(model, prefixes):
            return mode
    return "always_on"


def _thinking_on(cfg: dict) -> bool:
    return cfg.get("thinking", False) is True


def _may_think(cfg: dict) -> bool:
    """Whether a request for this config can spend tokens on thinking."""
    if _provider(cfg) != "anthropic":
        return False
    return _thinking_on(cfg) or _thinking_mode(_model(cfg)) == "always_on"


def _request_budget(cfg: dict) -> int:
    """max_tokens as sent: the answer budget plus any thinking allowance."""
    answer = int(cfg.get("max_tokens", 300) or 300)
    return answer + (THINKING_ALLOWANCE if _may_think(cfg) else 0)


def _thinking_param(cfg: dict) -> dict | None:
    """The ``thinking`` request field, or None to leave it out."""
    if _thinking_on(cfg):
        return {"type": "adaptive"}
    mode = _thinking_mode(_model(cfg))
    if mode == "disabled":
        return {"type": "disabled"}
    if mode == "between_tools":
        return {"type": "between_tools"}  # takes no other field
    return None  # default_off: nothing to send; always_on: cannot be sent


def _matches(model: str, prefixes: tuple[str, ...]) -> bool:
    return any(model.startswith(p) for p in prefixes)


def _cache_min_tokens(model: str) -> int:
    if model == "claude-sonnet-5":  # bare id, not caught by "claude-sonnet-5-"
        return 1024
    for prefixes, minimum in _CACHE_MIN_TOKENS:
        if _matches(model, prefixes):
            return minimum
    return _CACHE_MIN_DEFAULT


# --- Config helpers ---------------------------------------------------------

def _provider(cfg: dict) -> str:
    return str(cfg.get("provider") or "anthropic").strip().lower()


def _model(cfg: dict) -> str:
    return str(cfg.get("model") or DEFAULT_MODELS.get(_provider(cfg), "")).strip()


def _fields(cfg: dict) -> list[str]:
    return [str(f) for f in (cfg.get("fields") or [])]


def _api_key(cfg: dict, ctx: Context) -> str:
    own = cfg.get("key")
    if isinstance(own, str) and own.strip():
        # In a run, {{env.NAME}} has already been filled in; in validate it has
        # not, so look the name up.
        named = _ENV_KEY.match(own.strip())
        return str((ctx.env or {}).get(named.group(1), "") or "") if named else own.strip()
    return str((ctx.env or {}).get(KEY_NAMES.get(_provider(cfg), ""), "") or "")


def _fields_instruction(fields: list[str]) -> str:
    keys = ", ".join(f'"{f}"' for f in fields)
    return (
        "Respond with only a JSON object, no prose and no code fences. "
        f"It must have exactly these keys, each with a string value: {keys}."
    )


def _wants_structured(provider: str, model: str, fields: list[str]) -> bool:
    return bool(fields) and provider == "anthropic" and _matches(model, _STRUCTURED_MODELS)


def _effective_system(cfg: dict) -> str:
    """The system prompt as sent: the user's, plus the JSON instruction when
    ``fields`` is set and the provider cannot enforce a schema itself."""
    system = str(cfg.get("system") or "")
    fields = _fields(cfg)
    if fields and not _wants_structured(_provider(cfg), _model(cfg), fields):
        system = (system + "\n\n" if system else "") + _fields_instruction(fields)
    return system


# --- validate / estimate ----------------------------------------------------

def validate(cfg: dict, ctx: Context) -> list[str]:
    problems: list[str] = []

    unknown = sorted(set(cfg) - CONFIG_KEYS - RESERVED_KEYS)
    if unknown:
        problems.append(f"unknown key(s) for an ai column: {', '.join(unknown)}")

    prompt = cfg.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        problems.append("prompt is required and must be a non-empty string")
    if "system" in cfg and not isinstance(cfg["system"], str):
        problems.append("system must be a string")

    provider = _provider(cfg)
    if provider not in KEY_NAMES:
        problems.append(f'provider must be "anthropic" or "openai", not "{provider}"')
        return problems
    if cfg.get("base_url") and provider != "openai":
        problems.append("base_url is only supported with provider = \"openai\"")
    web = cfg.get("web", "off")
    if web not in ("off", "fallback", "always", False):
        problems.append('web must be "off", "fallback", or "always"')
    elif web in ("fallback", "always") and provider != "anthropic":
        problems.append("web is only supported with provider = \"anthropic\"")
    elif web == "fallback" and "web_when_empty" not in cfg:
        problems.append('web = "fallback" needs web_when_empty, e.g. web_when_empty = "{{site}}"')
    if "batch" in cfg and not isinstance(cfg["batch"], bool):
        problems.append("batch must be true or false")
    elif cfg.get("batch") and provider != "anthropic":
        problems.append("batch is only supported with provider = \"anthropic\"")

    own_key = cfg.get("key")
    if own_key is not None:
        named = _ENV_KEY.match(own_key.strip()) if isinstance(own_key, str) else None
        if not named:
            problems.append('key must name a key in .env, written as "{{env.NAME}}": a key itself never goes in the spec')
        elif not (ctx.env or {}).get(named.group(1)):
            problems.append(f"{named.group(1)} is not set (environment or .env)")
    # An OpenAI-compatible local endpoint may need no key, so only require it
    # for the real providers.
    elif not _api_key(cfg, ctx) and not (provider == "openai" and cfg.get("base_url")):
        problems.append(f"{KEY_NAMES[provider]} is not set (environment or .env)")

    model = _model(cfg)
    price = (ctx.pricing or {}).get(model)
    if not isinstance(price, dict) or not all(
        isinstance(price.get(k), (int, float)) for k in ("input", "output")
    ):
        problems.append(
            f'no price for model "{model}": add it to pricing.toml or to [pricing] in the spec'
        )

    max_tokens = cfg.get("max_tokens", 300)
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens < 1:
        problems.append("max_tokens must be a positive integer")
    retries = cfg.get("retries", 3)
    if not isinstance(retries, int) or isinstance(retries, bool) or retries < 0:
        problems.append("retries must be a non-negative integer")
    if "strip" in cfg and not isinstance(cfg["strip"], bool):
        problems.append("strip must be true or false")
    if "skip_token" in cfg and not isinstance(cfg["skip_token"], str):
        problems.append("skip_token must be a string")

    if "temperature" in cfg:
        temp = cfg["temperature"]
        if not isinstance(temp, (int, float)) or isinstance(temp, bool):
            problems.append("temperature must be a number")
        elif provider == "anthropic" and not _matches(model, _SAMPLING_MODELS):
            problems.append(f'model "{model}" rejects temperature; remove it')

    if "effort" in cfg and provider == "openai":
        if cfg["effort"] not in OPENAI_EFFORT:
            problems.append(f"effort for openai must be one of {', '.join(OPENAI_EFFORT)}")
        elif not model.startswith(_OPENAI_REASONING):
            problems.append(f'model "{model}" does not reason, so it takes no effort; remove it')
    elif "effort" in cfg:
        if cfg["effort"] not in EFFORT_LEVELS:
            problems.append(f"effort must be one of {', '.join(EFFORT_LEVELS)}")
        elif not _matches(model, _EFFORT_MODELS):
            problems.append(f'model "{model}" does not take effort; remove it')
        elif (cfg["effort"] in ("xhigh", "max") and not _thinking_on(cfg)
              and _thinking_mode(model) in ("disabled", "between_tools")):
            problems.append(
                f'model "{model}" only turns thinking off at effort high or below: '
                "lower effort or set thinking = true"
            )

    if "thinking" in cfg:
        if not isinstance(cfg["thinking"], bool):
            problems.append("thinking must be true or false")
        elif provider != "anthropic":
            problems.append("thinking is only supported with provider = \"anthropic\"")
        elif cfg["thinking"] and not _matches(model, _ADAPTIVE_MODELS):
            problems.append(f'model "{model}" has no adaptive thinking; remove thinking = true')

    if "fields" in cfg:
        fields = cfg["fields"]
        if not isinstance(fields, list) or not fields:
            problems.append("fields must be a non-empty list of names")
        elif not all(isinstance(f, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", f) for f in fields):
            problems.append("fields must be names made of letters, digits, and underscores")
        elif len(set(fields)) != len(fields):
            problems.append("fields must not repeat a name")

    return problems


def estimate(cfg: dict, n_rows: int, ctx: Context) -> float:
    price = (ctx.pricing or {}).get(_model(cfg))
    if not isinstance(price, dict):
        return 0.0  # validate() reports the missing price
    chars = len(_effective_system(cfg)) + len(str(cfg.get("prompt") or ""))
    input_tokens = chars / 3 + 1000
    output_tokens = _request_budget(cfg)  # answer budget plus any thinking allowance
    per_row = (input_tokens * float(price["input"]) + output_tokens * float(price["output"])) / 1e6
    if cfg.get("web", "off") in ("fallback", "always"):
        # For a row that reads the web: every search used, and the pages read (about
        # 15,000 tokens each, at most web_max_uses of them) as input. A fallback is
        # counted on one row in five, about the share of sites that cannot be read;
        # the cap still stops a run, since web rows never go into a batch.
        uses = int(cfg.get("web_max_uses", 3) or 3)
        web_row = uses * WEB_SEARCH_USD + (uses * 15000 * float(price["input"]) + WEB_EXTRA_TOKENS * float(price["output"])) / 1e6
        per_row += web_row * (1.0 if cfg.get("web") == "always" else WEB_FALLBACK_SHARE)
    return per_row * max(n_rows, 0)


# --- Cost -------------------------------------------------------------------

def _cost(price: dict, uncached: int, output: int, cache_read: int = 0, cache_write: int = 0) -> float:
    inp, out = float(price["input"]), float(price["output"])
    c_read = float(price.get("cache_read", inp))
    c_write = float(price.get("cache_write", inp))
    threshold = price.get("long_context_threshold")
    if threshold and uncached + cache_read + cache_write > threshold:
        scale = float(price.get("long_input", inp)) / inp if inp else 1.0
        inp, out = float(price.get("long_input", inp)), float(price.get("long_output", out))
        c_read, c_write = c_read * scale, c_write * scale
    return (uncached * inp + output * out + cache_read * c_read + cache_write * c_write) / 1e6


# --- Clients ----------------------------------------------------------------

_clients: dict[tuple, Any] = {}
_clients_lock = threading.Lock()


def _make_client(provider: str, api_key: str, base_url: str | None) -> Any:
    """Build an SDK client. SDK retries are off: run() does its own."""
    if provider == "anthropic":
        import anthropic
        return anthropic.Anthropic(api_key=api_key, max_retries=0, timeout=REQUEST_TIMEOUT)
    import openai
    return openai.OpenAI(
        api_key=api_key or "unused", base_url=base_url or None,
        max_retries=0, timeout=REQUEST_TIMEOUT,
    )


def _get_client(provider: str, api_key: str, base_url: str | None) -> Any:
    # Key the cache on a hash so the raw key is not held in another structure.
    cache_key = (provider, hashlib.sha256(api_key.encode()).hexdigest(), base_url or "")
    with _clients_lock:
        client = _clients.get(cache_key)
        if client is None:
            client = _make_client(provider, api_key, base_url)
            _clients[cache_key] = client
        return client


# --- Errors -----------------------------------------------------------------

class _Permanent(Exception):
    """A failure that retrying will not fix."""


def _classify(exc: Exception) -> bool:
    """True if ``exc`` is worth retrying."""
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__
    if name in ("APITimeoutError", "APIConnectionError", "RateLimitError", "InternalServerError"):
        return True
    if isinstance(status, int):
        return status in (408, 409, 429) or status >= 500
    return False


def _describe(exc: Exception, api_key: str) -> str:
    status = getattr(exc, "status_code", None)
    message = getattr(exc, "message", None) or str(exc)
    text = f"{type(exc).__name__}" + (f" ({status})" if status else "") + f": {message}"
    if api_key and len(api_key) >= 4:
        text = text.replace(api_key, "***")
    return text


# --- Answer post-processing -------------------------------------------------

_QUOTE_PAIRS = {'"': '"', "'": "'", "`": "`", "“": "”", "‘": "’"}
_SKIP_STRIP = " \t\r\n.\"'`“”‘’"


def _is_skip(text: str, token: str) -> bool:
    return bool(token) and text.strip(_SKIP_STRIP).casefold() == token.strip().casefold()


def _strip_quotes(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and _QUOTE_PAIRS.get(text[0]) == text[-1]:
        text = text[1:-1].strip()
    return text


def _parse_json_object(text: str) -> dict | None:
    """Find the first JSON object in ``text``, tolerating fences and prose."""
    cleaned = re.sub(r"```(?:json)?", "", text, flags=re.IGNORECASE).strip()
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", cleaned):
        try:
            obj, _ = decoder.raw_decode(cleaned, match.start())
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


# --- Provider calls ---------------------------------------------------------
# Each returns (text, input_uncached, output, cache_read, cache_write, stop_reason).

def batchable(cfg: dict) -> bool:
    """A row that reads the web runs on its own, under the cost cap, never in a batch."""
    return not wants_web(cfg)


def wants_web(cfg: dict) -> bool:
    """This row reads the web itself: always, or as the fallback when its input came out empty."""
    web = cfg.get("web", "off")
    return web == "always" or (web == "fallback" and not str(cfg.get("web_when_empty") or "").strip())


def _anthropic_params(cfg: dict, model: str, prompt: str, budget: int) -> dict:
    """The request for one cell, as the Messages API takes it (output_config
    under extra_body, which SDK 0.76.0 needs; a batch request lifts it out)."""
    fields = _fields(cfg)
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": budget,
        "messages": [{"role": "user", "content": prompt}],
    }
    if wants_web(cfg):
        uses = int(cfg.get("web_max_uses", 3) or 3)
        kwargs["max_tokens"] = budget + WEB_EXTRA_TOKENS
        kwargs["messages"][0]["content"] = prompt + WEB_NOTE.format(url=str(cfg.get("web_url") or "").strip() or "the company's website")
        kwargs["tools"] = [{"type": WEB_TOOLS[0], "name": "web_search", "max_uses": uses},
                           {"type": WEB_TOOLS[1], "name": "web_fetch", "max_uses": uses}]
    thinking = _thinking_param(cfg)
    if thinking is not None:
        kwargs["thinking"] = thinking
    system = _effective_system(cfg)
    if system:
        # The same system prompt repeats on every row, so cache it once it is
        # long enough to qualify (rough estimate: four characters per token).
        if len(system) / 4 >= _cache_min_tokens(model):
            kwargs["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        else:
            kwargs["system"] = system
    if "temperature" in cfg:
        kwargs["temperature"] = cfg["temperature"]

    # SDK 0.76.0 has no output_config argument, so it goes in extra_body.
    output_config: dict[str, Any] = {}
    if _matches(model, _EFFORT_MODELS):
        output_config["effort"] = cfg.get("effort", "low")
    if _wants_structured("anthropic", model, fields):
        output_config["format"] = {
            "type": "json_schema",
            "schema": {
                "type": "object",
                "properties": {f: {"type": "string"} for f in fields},
                "required": fields,
                "additionalProperties": False,
            },
        }
    if output_config:
        kwargs["extra_body"] = {"output_config": output_config}
    return kwargs


def _call_anthropic(client: Any, cfg: dict, model: str, prompt: str, budget: int) -> tuple:
    params = _anthropic_params(cfg, model, prompt, budget)
    total = None
    for _ in range(3):
        response = client.messages.create(**params)
        part = _read_anthropic(response)
        total = part if total is None else _add(total, part)
        if part[5] != "pause_turn":
            break
        # The server's tool loop paused: send its turn back as it was and it carries on.
        params = {**params, "messages": [*params["messages"], {"role": "assistant", "content": _blocks(response)}]}
    return total


def _blocks(response: Any) -> list:
    to_dict = getattr(response, "to_dict", None)
    return to_dict()["content"] if callable(to_dict) else list(response.content)


def _after_mark(text: str) -> str:
    """A web row's answer: what follows the last ANSWER: mark, without the notes before it."""
    at = text.rfind(WEB_MARK)
    return text[at + len(WEB_MARK):].strip() if at >= 0 else text


def _add(a: tuple, b: tuple) -> tuple:
    """Two calls' usage summed; the later call's text and stop reason."""
    return (b[0], a[1] + b[1], a[2] + b[2], a[3] + b[3], a[4] + b[4], b[5], a[6] + b[6])


def _read_anthropic(response: Any) -> tuple:
    """(text, uncached, output, cache read, cache write, stop reason, web searches).
    Only the text after the last tool use counts: before it the model is narrating."""
    blocks = list(response.content or [])
    last_tool = max((i for i, b in enumerate(blocks)
                     if getattr(b, "type", "") == "server_tool_use" or str(getattr(b, "type", "")).endswith("_tool_result")),
                    default=-1)
    # Read blocks by type: current models can return thinking blocks first.
    text = "".join(getattr(b, "text", "") or "" for b in blocks[last_tool + 1:] if getattr(b, "type", "") == "text")
    usage = response.usage
    server = getattr(usage, "server_tool_use", None)
    return (
        text,
        int(getattr(usage, "input_tokens", 0) or 0),
        int(getattr(usage, "output_tokens", 0) or 0),
        int(getattr(usage, "cache_read_input_tokens", 0) or 0),
        int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
        str(response.stop_reason or ""),
        int(getattr(server, "web_search_requests", 0) or 0) if server is not None else 0,
    )


def _call_openai(client: Any, cfg: dict, model: str, prompt: str, budget: int) -> tuple:
    messages = []
    system = _effective_system(cfg)
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    kwargs: dict[str, Any] = {"model": model, "messages": messages}
    max_tokens = budget
    if cfg.get("base_url"):
        kwargs["max_tokens"] = max_tokens  # what most compatible servers understand
    else:
        kwargs["max_completion_tokens"] = max_tokens
        if _fields(cfg):
            kwargs["response_format"] = {"type": "json_object"}
    if "temperature" in cfg:
        kwargs["temperature"] = cfg["temperature"]
    if cfg.get("effort"):
        kwargs["reasoning_effort"] = cfg["effort"]

    response = client.chat.completions.create(**kwargs)
    choice = response.choices[0] if response.choices else None
    text = (choice.message.content or "") if choice is not None else ""
    usage = response.usage
    prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
    details = getattr(usage, "prompt_tokens_details", None)
    cached = int(getattr(details, "cached_tokens", 0) or 0)
    finish = str(getattr(choice, "finish_reason", "") or "")
    # OpenAI's prompt_tokens includes the cached ones.
    return text, prompt_tokens - cached, int(getattr(usage, "completion_tokens", 0) or 0), cached, 0, finish, 0


# --- run ----------------------------------------------------------------------

def run(cfg: dict, ctx: Context) -> Result:
    started = time.monotonic()
    meta: dict[str, Any] = {"attempts": 0}
    api_key = ""
    try:
        provider = _provider(cfg)
        model = _model(cfg)
        source = f"{provider}:{model}"
        api_key = _api_key(cfg, ctx)

        prompt = str(cfg.get("prompt") or "")
        if not prompt.strip():
            return Result.skipped("empty prompt", source=source)
        if provider not in KEY_NAMES:
            return Result.fail(f"unknown provider {provider!r}", retryable=False, source=source)
        price = (ctx.pricing or {}).get(model)
        if not isinstance(price, dict) or "input" not in price or "output" not in price:
            return Result.fail(f"no price for model {model!r}", retryable=False, source=source)
        if not api_key and not (provider == "openai" and cfg.get("base_url")):
            return Result.fail(f"{KEY_NAMES[provider]} is not set", retryable=False, source=source)

        client = _get_client(provider, api_key, cfg.get("base_url"))
        call = _call_anthropic if provider == "anthropic" else _call_openai
        retries = int(cfg.get("retries", 3))

        def finish_meta() -> None:
            meta["elapsed_ms"] = int((time.monotonic() - started) * 1000)

        def call_with_retries(budget: int) -> tuple | str:
            """One request, retried on transient errors. Returns the call's
            tuple, or an error string (prefixed "permanent:" if not retryable)."""
            last_error = ""
            for attempt in range(retries + 1):
                meta["attempts"] += 1
                try:
                    return call(client, cfg, model, prompt, budget)
                except Exception as exc:  # SDK errors, classified below
                    last_error = _describe(exc, api_key)
                    if not _classify(exc):
                        return "permanent:" + last_error
                    if attempt < retries:
                        delay = min(BACKOFF_BASE * 2 ** attempt, BACKOFF_MAX)
                        time.sleep(delay + random.uniform(0, delay / 2 if delay else 0))
            return f"gave up after {retries + 1} attempts: {last_error}"

        budget = _request_budget(cfg)
        cost = 0.0
        tokens_in = tokens_out = total_read = total_write = web_searches = 0
        for budget_try in range(2):
            meta["request_max_tokens"] = budget
            outcome = call_with_retries(budget)
            if isinstance(outcome, str):
                finish_meta()
                permanent = outcome.startswith("permanent:")
                return Result.fail(outcome.removeprefix("permanent:"), retryable=not permanent,
                                   source=source, cost_usd=cost, meta=meta)
            text, uncached, output, c_read, c_write, stop, searches = outcome
            # Every attempt that got an answer back was billed, so count them all.
            cost += _cost(price, uncached, output, c_read, c_write) + searches * WEB_SEARCH_USD
            web_searches += searches
            tokens_in += uncached + c_read + c_write
            tokens_out += output
            total_read += c_read
            total_write += c_write
            ran_out = stop in ("max_tokens", "length") and not text.strip()
            if ran_out and budget_try == 0:
                # Thinking used the whole budget before any answer: try once
                # more with twice the room.
                meta["budget_retry"] = True
                budget *= 2
                continue
            break

        finish_meta()
        meta.update(input_tokens=tokens_in, output_tokens=tokens_out, stop_reason=stop)
        if total_read or total_write:
            meta.update(cache_read_tokens=total_read, cache_write_tokens=total_write)
        if wants_web(cfg):
            meta.update(web=True, web_searches=web_searches)
            text = _after_mark(text)
        return _answer(cfg, text, stop, budget, {"source": source, "cost_usd": cost, "meta": meta})

    except Exception as exc:  # run() must never raise
        meta["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        return Result.fail(f"internal error: {_describe(exc, api_key)}", retryable=True, meta=meta)


def _answer(cfg: dict, text: str, stop: str, budget: int, common: dict) -> Result:
    """What the model said, made into a cell: refusals, cut-off answers, the skip
    token, and fields handled the same way for a single call and for a batch."""
    truncated = stop in ("max_tokens", "length")
    if truncated:
        common["meta"]["truncated"] = True

    if stop == "refusal":
        return Result.fail("the model declined this request (stop_reason refusal)",
                           retryable=False, **common)
    if stop == "schema_enforcement_failed":  # Opus 5.6 and Sonnet 5.6: a 200 with missing or unfinished JSON
        return Result.fail("the answer did not match the fields asked for", retryable=True, **common)
    if truncated and not text.strip():
        # Retryable: a budget failure should be tried again next run, not cached.
        return Result.fail(
            f"cut off by the token limit before any answer, even at max_tokens {budget}; "
            "raise max_tokens", retryable=True, **common)

    skip_token = str(cfg.get("skip_token", "SKIP"))
    fields = _fields(cfg)
    if fields:
        if _is_skip(text, skip_token):
            return Result.empty(**common)
        obj = _parse_json_object(text)
        missing = [f for f in fields if obj is None or f not in obj]
        if obj is None or missing:
            why = "no JSON object" if obj is None else f"missing key(s) {', '.join(missing)}"
            return Result.fail(f"unparseable answer ({why}): {text[:200]}", retryable=True, **common)
        values = {f: _as_text(obj[f]).strip() for f in fields}
        # A field the model could not fill comes back as the skip token: blank
        # it. The whole cell is empty when the first field is skipped, or when
        # most fields are. The second rule is from a live run: a model meaning
        # to skip everything returned {"sells": "SGRAPH", "buyer": "SKIP",
        # "evidence": "SKIP"}, and the stray token would have shipped as data.
        skipped = [f for f in fields if _is_skip(values[f], skip_token)]
        if fields[0] in skipped or len(skipped) * 2 > len(fields):
            return Result.empty(**common)
        for f in skipped:
            values[f] = ""
        return Result.ok(values[fields[0]], fields=values, **common)

    if _is_skip(text, skip_token):
        return Result.empty(**common)
    if cfg.get("strip", True):
        text = _strip_quotes(text)
    return Result.ok(text, **common)


# --- Many cells at once, at half price ----------------------------------------

# A batch is paid for once Anthropic accepts it, whether or not the run that sent it is
# still waiting. So its id is written down at once, and a later run for the same cells
# picks that batch up instead of sending, and paying for, a second one.
BATCH_LEDGER_DAYS = 28      # Anthropic keeps a batch's results for 29 days
_ledger_lock = threading.Lock()


def _ledger_path():
    return env.home() / "batches.json"


def _ledger_read() -> dict:
    try:
        data = json.loads(_ledger_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _ledger_change(digest: str, entry: dict | None) -> None:
    """Write one batch down, or cross it off. Never raises: the ledger is a safeguard, not a step."""
    with _ledger_lock:
        try:
            entries = _ledger_read()
            cutoff = time.time() - BATCH_LEDGER_DAYS * 86400
            entries = {k: v for k, v in entries.items() if isinstance(v, dict) and v.get("sent", 0) > cutoff}
            if entry is None:
                entries.pop(digest, None)
            else:
                entries[digest] = entry
            path = _ledger_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(entries, indent=1), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass


def _batch_digest(requests: list[dict]) -> str:
    return hashlib.sha256(json.dumps(requests, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _pick_up(client, digest: str):
    """The batch an earlier run sent for exactly these requests, if it is still there to read."""
    entry = _ledger_read().get(digest)
    if not isinstance(entry, dict) or not entry.get("id"):
        return None
    if entry.get("sent", 0) < time.time() - BATCH_LEDGER_DAYS * 86400:
        _ledger_change(digest, None)
        return None
    try:
        batch = client.messages.batches.retrieve(entry["id"])
    except Exception:
        _ledger_change(digest, None)   # another account's batch, or one that is gone
        return None
    if getattr(batch, "processing_status", "") not in ("in_progress", "ended"):
        _ledger_change(digest, None)   # being cancelled: send it again
        return None
    return batch


def run_many(cfgs: list[dict], ctx: Context, say=None) -> list[Result]:
    """Cells of one column through Anthropic's Message Batches API, at half the
    price, one Result per config in order. The runner calls this on a full run of
    a column with ``batch = true``. It waits for the batch to end: most end within
    the hour, none later than 24 hours. A cell whose thinking used its whole
    budget is asked again the ordinary way, with more room."""
    say = say or (lambda _message: None)
    started = time.monotonic()
    results: list[Result | None] = [None] * len(cfgs)
    if not cfgs:
        return []
    model = _model(cfgs[0])
    source = f"anthropic:{model}"
    api_key = ""
    try:
        api_key = _api_key(cfgs[0], ctx)
        price = (ctx.pricing or {}).get(model)
        if not isinstance(price, dict) or "input" not in price or "output" not in price:
            return [Result.fail(f"no price for model {model!r}", retryable=False, source=source)] * len(cfgs)
        if not api_key:
            return [Result.fail(f"{KEY_NAMES['anthropic']} is not set", retryable=False, source=source)] * len(cfgs)
        client = _get_client("anthropic", api_key, None)

        todo: list[tuple[int, int, dict]] = []
        for i, cfg in enumerate(cfgs):
            prompt = str(cfg.get("prompt") or "")
            if not prompt.strip():
                results[i] = Result.skipped("empty prompt", source=source)
                continue
            budget = _request_budget(cfg)
            params = _anthropic_params(cfg, _model(cfg), prompt, budget)
            params.update(params.pop("extra_body", None) or {})  # a batch takes it in the body
            todo.append((i, budget, params))

        for start in range(0, len(todo), BATCH_CHUNK):
            part = todo[start:start + BATCH_CHUNK]
            by_id = {f"c{i}": (i, budget) for i, budget, _ in part}
            requests = [{"custom_id": f"c{i}", "params": params} for i, _, params in part]
            digest = _batch_digest(requests)
            batch = _pick_up(client, digest)
            if batch is not None:
                say(f"    batch {batch.id}: sent by an earlier run for these same {len(part)} cells; "
                    f"picked up instead of sending, and paying for, a second one")
            else:
                try:
                    batch = client.messages.batches.create(requests=requests)
                except Exception as exc:
                    why = _describe(exc, api_key)
                    for i, _, _ in part:
                        results[i] = Result.fail(f"the batch was not accepted: {why}", retryable=_classify(exc),
                                                 source=source)
                    continue
                _ledger_change(digest, {"id": batch.id, "sent": time.time(), "requests": len(part), "model": model})
                say(f"    batch {batch.id}: {len(part)} requests sent, waiting for Anthropic")
            wait = BATCH_POLL_FIRST
            while getattr(batch, "processing_status", "") != "ended":
                if time.monotonic() - started > BATCH_GIVE_UP:
                    break
                time.sleep(wait)
                wait = min(wait * 1.5, BATCH_POLL_MAX)
                try:
                    batch = client.messages.batches.retrieve(batch.id)
                except Exception:
                    continue  # a failed look is not a failed batch; look again
                counts = getattr(batch, "request_counts", None)
                if counts is not None:
                    done = sum(int(getattr(counts, k, 0) or 0) for k in ("succeeded", "errored", "canceled", "expired"))
                    say(f"    batch {batch.id}: {done} of {len(part)} done")
            if getattr(batch, "processing_status", "") != "ended":
                for i, _, _ in part:
                    results[i] = Result.fail(f"batch {batch.id} had not ended after 24 hours", source=source)
                continue

            for item in client.messages.batches.results(batch.id):
                found = by_id.get(getattr(item, "custom_id", ""))
                if found is None:
                    continue
                i, budget = found
                outcome = item.result
                meta: dict[str, Any] = {"attempts": 1, "batch": batch.id, "request_max_tokens": budget,
                                        "elapsed_ms": int((time.monotonic() - started) * 1000)}
                if outcome.type != "succeeded":
                    error = getattr(outcome, "error", None)
                    detail = getattr(getattr(error, "error", error), "message", "") or getattr(outcome, "type", "")
                    results[i] = Result.fail(ctx.scrub(f"the batch request {outcome.type}: {detail}")[:300],
                                             retryable=True, source=source, meta=meta)
                    continue
                text, uncached, output, c_read, c_write, stop, searches = _read_anthropic(outcome.message)
                cost = _cost(price, uncached, output, c_read, c_write) * BATCH_DISCOUNT + searches * WEB_SEARCH_USD
                if stop == "pause_turn" or stop == "max_tokens" and not text.strip():
                    # Thinking used the whole budget, or the web tools paused: the ordinary path
                    # asks again, with more room, and carries a paused turn on.
                    again = run(cfgs[i], ctx)
                    again.cost_usd += cost
                    again.meta = {**(again.meta or {}), "batch_first_try": batch.id}
                    results[i] = again
                    continue
                meta.update(input_tokens=uncached + c_read + c_write, output_tokens=output, stop_reason=stop)
                if wants_web(cfgs[i]):
                    meta.update(web=True, web_searches=searches)
                    text = _after_mark(text)
                if c_read or c_write:
                    meta.update(cache_read_tokens=c_read, cache_write_tokens=c_write)
                results[i] = _answer(cfgs[i], text, stop, budget, {"source": source, "cost_usd": cost, "meta": meta})
            for i, _, _ in part:
                if results[i] is None:
                    results[i] = Result.fail(f"no result came back from batch {batch.id}", source=source)
            _ledger_change(digest, None)   # read: nothing left to pick up
        return [r if r is not None else Result.fail("not sent", source=source) for r in results]
    except Exception as exc:  # like run(), never raise: what came back stands
        why = f"batch failed: {_describe(exc, api_key)}"
        return [r if r is not None else Result.fail(why, retryable=True, source=source) for r in results]
