"""Every model call goes through this file. agent.py also has one tool loop per provider (OpenAI and Anthropic message formats differ)."""
import base64
import json
import mimetypes
import os
import time
import uuid
from collections import defaultdict
from pathlib import Path

import anthropic
from pydantic import BaseModel, ValidationError

_ENV = Path(__file__).resolve().parent.parent / ".env"  # repo-root .env, never packaged
if _ENV.exists():
    for _line in _ENV.read_text().splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"'))

MODEL = os.environ.get("MODEL", "claude-opus-5-5")
# Next to this file, not the cwd: the log lands in the same place however the code is launched.
LOG_PATH = str(Path(__file__).resolve().parent / "runs" / "llm_calls.jsonl")
RUN_ID = uuid.uuid4().hex[:8]  # one per process, so reports can pick out the final run

# The SDK already retries 429, 5xx and connection errors with exponential backoff.
client = anthropic.Anthropic(max_retries=4)

# Provider: PROVIDER if set, else OpenAI when its key is present (the submitted run), else Anthropic.
PROVIDER = os.environ.get("PROVIDER") or ("openai" if os.environ.get("OPENAI_API_KEY") else "anthropic")
OPENAI_MODELS = {"agent": os.environ.get("AGENT_MODEL", "gpt-5.5"), "vision": "gpt-5.5"}
_oai = None


IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


def media_block(path) -> dict:
    """A Claude content block for a PDF or image, so the model reads the file itself."""
    p = Path(path)
    data = base64.standard_b64encode(p.read_bytes()).decode()
    ext = p.suffix.lower()
    if ext == ".pdf":
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}}
    if ext in IMAGE_TYPES:
        return {"type": "image", "source": {"type": "base64", "media_type": IMAGE_TYPES[ext], "data": data}}
    raise ValueError(f"not a pdf or image: {path} ({mimetypes.guess_type(p)[0]})")


def openai_client():
    global _oai
    if _oai is None:
        import openai
        _oai = openai.OpenAI(max_retries=4)
    return _oai


def ask_openai(prompt, schema, system=None, files=(), model=None):
    """Structured call on OpenAI: JSON output validated against `schema`; None on any failure."""
    import openai
    content = []
    for f in files:
        b64 = base64.standard_b64encode(Path(f).read_bytes()).decode()
        mime = "image/png" if str(f).lower().endswith(".png") else "image/jpeg"
        content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "high"}})
    content.append({"type": "text", "text": prompt + "\n\nReturn only a JSON object matching this JSON schema:\n"
                    + json.dumps(schema.model_json_schema())})
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content}]
    model = model or OPENAI_MODELS["vision"]
    try:
        check_budget()
    except BudgetExceeded as e:
        log("api_error", provider="openai", error=str(e))
        return None
    try:
        r = openai_client().chat.completions.create(model=model, messages=msgs, response_format={"type": "json_object"},
                                                    max_completion_tokens=8000)
    except openai.APIError as e:
        log("api_error", provider="openai", error=str(e)[:300])
        return None
    u = r.usage
    try:
        out = schema.model_validate_json(r.choices[0].message.content)
    except (ValidationError, TypeError) as e:
        log("invalid_output", model=model, input_tokens=u.prompt_tokens, output_tokens=u.completion_tokens,
            error=str(e)[:300])
        return None
    log("ok", schema=schema.__name__, output=out.model_dump(), model=model, input_tokens=u.prompt_tokens,
        output_tokens=u.completion_tokens)
    return out


PRICE = {"gpt-5.5": (5.0, 30.0), "gpt-4.1-mini": (0.40, 1.60), "gpt-4.1": (2.0, 8.0), "claude-opus-5-5": (4.0, 20.0),
         "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}  # USD per million tokens, list prices
BUDGET_USD = float(os.environ.get("BUDGET_USD") or "inf")  # hard cap for this process; no call is made once reached
SPENT = [0.0]


class BudgetExceeded(RuntimeError):
    pass


def check_budget():
    if SPENT[0] >= BUDGET_USD:
        raise BudgetExceeded(f"spend cap reached: ${SPENT[0]:.2f} of ${BUDGET_USD:.2f}")


def log(kind: str, **fields) -> None:
    if "input_tokens" in fields and fields.get("model"):
        m = next((k for k in sorted(PRICE, key=len, reverse=True) if str(fields["model"]).startswith(k)), None)
        if m:
            SPENT[0] += fields["input_tokens"] / 1e6 * PRICE[m][0] + fields.get("output_tokens", 0) / 1e6 * PRICE[m][1]
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a") as f:
        f.write(json.dumps({"t": round(time.time(), 3), "run": RUN_ID, "kind": kind, **fields}, default=str) + "\n")


def available() -> bool:
    """True if credentials are configured. Check once at start and say in the logs if you run rules-only."""
    if PROVIDER == "openai":
        return bool(os.environ.get("OPENAI_API_KEY"))
    try:
        return bool(client.api_key or client.auth_token)
    except AttributeError:
        return False


def _usage(r) -> dict:
    u = getattr(r, "usage", None)
    return {"model": getattr(r, "model", None) or MODEL, "input_tokens": getattr(u, "input_tokens", 0) or 0,
            "output_tokens": getattr(u, "output_tokens", 0) or 0}


def ask(prompt: str, schema: type[BaseModel], system: str | None = None, files: list[str] = (),
        model: str | None = None) -> BaseModel | None:
    """One structured call, validated against `schema`. `files` are PDFs or images the model reads itself.

    Returns None on any failure, so the caller falls back to its deterministic rule.
    A bad model answer, or no credentials at all, can never crash the run.
    """
    if PROVIDER == "openai":
        return ask_openai(prompt, schema, system=system, files=files, model=OPENAI_MODELS["vision"])
    kwargs = {"system": system} if system else {}
    content = [media_block(f) for f in files] + [{"type": "text", "text": prompt}]
    try:
        r = client.messages.parse(
            model=model or MODEL,
            max_tokens=16000,
            messages=[{"role": "user", "content": content}],
            output_format=schema,
            **kwargs,
        )
    except ValidationError as e:
        log("invalid_output", error=str(e)[:500])
        return None
    except anthropic.BadRequestError as e:
        log("bad_request", error=e.message)
        return None
    except anthropic.RateLimitError:
        log("rate_limited_after_retries")
        return None
    except anthropic.APIStatusError as e:
        log("api_error", status=e.status_code, error=e.message)
        return None
    except anthropic.APIConnectionError:
        log("connection_error")
        return None
    except TypeError as e:  # the SDK raises this when no API key or token is configured
        log("no_credentials", error=str(e)[:200])
        return None

    if r.stop_reason in ("refusal", "max_tokens"):
        log("no_answer", stop_reason=r.stop_reason, **_usage(r))
        return None
    log("ok", schema=schema.__name__, output=r.parsed_output.model_dump(), **_usage(r))
    return r.parsed_output


def usage_report(prices: dict[str, tuple[float, float]], n_requests: int, run: str | None = None,
                 path: str | None = None, sample_ids: set | None = None) -> str:
    """Markdown usage table for one run (default: the latest run in the log) from the logged token counts.

    prices: model -> (USD per million input tokens, USD per million output tokens). Look them up on the day.
    """
    rows = [json.loads(l) for l in open(LOG_PATH)] if os.path.exists(LOG_PATH) else []
    run = run or (rows[-1]["run"] if rows and "run" in rows[-1] else None)
    per = defaultdict(lambda: [0, 0, 0])  # model -> calls, input, output
    for r in rows:
        if r.get("run") == run and "input_tokens" in r:
            p = per[r["model"]]
            p[0] += 1
            p[1] += r["input_tokens"]
            p[2] += r["output_tokens"]
    n = max(n_requests, 1)
    lines = [f"# Usage report (run {run})", "",
             "| provider | model | calls | input tokens | output tokens | total tokens | tokens / request | est. cost (USD) | cost / request |",
             "|---|---|---|---|---|---|---|---|---|"]
    tot = [0, 0, 0, 0.0]
    for model, (calls, i, o) in sorted(per.items()):
        pin, pout = prices.get(model, (0.0, 0.0))
        cost = i / 1e6 * pin + o / 1e6 * pout
        lines.append(f"| {'openai' if model.startswith(('gpt', 'o3', 'o4')) else 'anthropic'} | {model} | {calls} | {i} | {o} | {i + o} | {(i + o) / n:.0f} | {cost:.4f} | {cost / n:.5f} |")
        tot = [tot[0] + calls, tot[1] + i, tot[2] + o, tot[3] + cost]
    lines.append(f"| **overall** | | {tot[0]} | {tot[1]} | {tot[2]} | {tot[1] + tot[2]} | {(tot[1] + tot[2]) / n:.0f} | "
                 f"{tot[3]:.4f} | {tot[3] / n:.5f} |")
    mine = [r for r in rows if r.get("run") == run and "input_tokens" in r and r.get("case") in (sample_ids or ())]
    if mine:
        i, o = sum(r["input_tokens"] for r in mine), sum(r["output_tokens"] for r in mine)
        usd = sum(r["input_tokens"] / 1e6 * prices[r["model"]][0] + r["output_tokens"] / 1e6 * prices[r["model"]][1] for r in mine)
        lines += ["", f"The same command also scores the {len(sample_ids)} sample requests for the accuracy table. Their {len(mine)} agent calls "
                  f"({i + o:,} tokens, ${usd:.2f}) are included above. Without them, the {n_requests} scored requests took "
                  f"{tot[0] - len(mine):,} calls, {(tot[1] + tot[2] - i - o) / n:,.0f} tokens and ${(tot[3] - usd) / n:.4f} per request "
                  f"(${tot[3] - usd:.2f} in total)."]
    lines += ["", f"{n_requests} requests. Model calls that failed before a response carry no tokens and are not counted.",
              f"Prices used (USD per million tokens, input/output): {prices or 'none given'}."]
    text = "\n".join(lines) + "\n"
    if path:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        open(path, "w").write(text)
    return text
