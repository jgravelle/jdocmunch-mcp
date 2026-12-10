"""Three-tier summarization for doc sections: heading > AI > title fallback."""

import json
import logging
import os
import re
import threading
from typing import Optional
from urllib.parse import urlparse

from ..parser.sections import Section

_SUMMARY_LINE_RE = re.compile(r"^(\d+)\.\s+(.+)")
logger = logging.getLogger(__name__)


def _build_prompt(sections: list) -> str:
    lines = [
        "Summarize each documentation section in ONE short sentence (max 15 words).",
        "Focus on what the section covers.",
        "",
        "Input:",
    ]
    for i, sec in enumerate(sections, 1):
        snippet = sec.content[:200].replace("\n", " ")
        lines.append(f"{i}. [{sec.title}] {snippet}")
    lines.extend([
        "",
        "Output format: NUMBER. SUMMARY",
        "Example: 1. Explains how to install the package via pip.",
        "",
        "Summaries:",
    ])
    return "\n".join(lines)


def _parse_response(text: str, expected_count: int) -> list:
    """Parse numbered summary lines from AI response."""
    summaries = [""] * expected_count
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        m = _SUMMARY_LINE_RE.match(line)
        if m:
            num = int(m.group(1))
            if 1 <= num <= expected_count:
                summaries[num - 1] = m.group(2).strip()
    return summaries


def heading_summary(section: Section) -> str:
    """Tier 1: Use heading text as a natural summary (free, deterministic).

    For sections whose title is descriptive, the heading IS the summary.
    Returns up to 120 chars of the title.
    """
    return section.title[:120]


def title_fallback(section: Section) -> str:
    """Tier 3: Generate a summary from the section title when all else fails."""
    level_label = {0: "Root", 1: "Section", 2: "Subsection"}.get(section.level, "Section")
    return f"{level_label}: {section.title[:100]}"


# ---------------------------------------------------------------------------
# Request settings: temperature, extra body, token-limit key (jdoc#240)
# ---------------------------------------------------------------------------

def _resolve_temperature() -> Optional[float]:
    """The temperature to send, or None for "never send one" (jdoc#240).

    Unset means 0.0, the value every request carried before. ``null`` (or
    ``none``) sends none. Ported from jcodemunch-mcp #1722.
    """
    raw = os.environ.get("JDOCMUNCH_SUMMARIZER_TEMPERATURE", "").strip()
    if not raw:
        return 0.0
    if raw.lower() in ("null", "none"):
        return None
    try:
        return float(raw)
    except ValueError:
        logger.warning("JDOCMUNCH_SUMMARIZER_TEMPERATURE must be a number or null; sending 0")
        return 0.0


def _resolve_extra_body() -> dict:
    """``JDOCMUNCH_SUMMARIZER_EXTRA_BODY``: a JSON object merged into every
    summarizer request, e.g. ``{"thinking": {"type": "disabled"}}``. {} when
    unset or not a JSON object."""
    raw = os.environ.get("JDOCMUNCH_SUMMARIZER_EXTRA_BODY", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        logger.warning("JDOCMUNCH_SUMMARIZER_EXTRA_BODY is not valid JSON; ignoring: %s", exc)
        return {}
    if not isinstance(parsed, dict):
        logger.warning("JDOCMUNCH_SUMMARIZER_EXTRA_BODY must be a JSON object; ignoring")
        return {}
    return parsed


#: ``(provider, endpoint, model)`` that refused ``temperature`` in this
#: process. The first refusal retries that batch once without it; the model is
#: recorded only after that retry succeeds, so a misread error costs one
#: request, never the setting for the rest of the process.
_TEMPERATURE_REFUSED: set = set()
_TEMPERATURE_REFUSED_LOCK = threading.Lock()


def _temperature_refused(key: tuple) -> bool:
    with _TEMPERATURE_REFUSED_LOCK:
        return key in _TEMPERATURE_REFUSED


def _remember_temperature_refused(key: tuple, reason: str) -> None:
    with _TEMPERATURE_REFUSED_LOCK:
        new = key not in _TEMPERATURE_REFUSED
        _TEMPERATURE_REFUSED.add(key)
    if new:
        logger.warning(
            "summarizer model %s refused a request carrying temperature (%s); the "
            "retry without it succeeded, so none is sent to it for the rest of this "
            "process (set JDOCMUNCH_SUMMARIZER_TEMPERATURE=null to never send one)",
            key[2], reason[:200],
        )


#: How a server says it will not take the parameter. The word alone is not
#: enough: an unrelated 400 can echo the request, and the request carries the
#: user's documents, which may well say "temperature".
_REFUSAL_RE = re.compile(
    r"temperature[^.\n]{0,60}?(?:deprecated|not supported|unsupported|not allowed|"
    r"does not support|is not available|cannot be (?:set|used))"
    r"|(?:unsupported|unknown|unrecognized|unexpected|extra)[^.\n]{0,40}?"
    r"(?:parameter|argument|field|keyword|inputs?)[^.\n]{0,20}?['\"`]?temperature\b",
    re.IGNORECASE,
)


def _error_message(exc: BaseException) -> tuple:
    """``(message, param)`` from an API error's structured body, else
    ``(str(exc), "")``. Only the server's own message and ``param`` are read,
    never the raw body, which may echo the prompt."""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            param = err.get("param")
            return err["message"], param if isinstance(param, str) else ""
        if isinstance(err, str):
            return err, ""
    return str(exc), ""


def _rejects_temperature(exc: BaseException) -> Optional[str]:
    """The server's reason when *exc* refuses ``temperature``, else None.

    The Anthropic SDK raises a client-side ``TypeError`` for the keyword on
    newer models, and the APIs answer 400 naming the parameter. Any other
    failure is not this, and retrying it without temperature would hide it.
    """
    if isinstance(exc, TypeError):
        text = str(exc)
        return text if "'temperature'" in text and "keyword argument" in text else None
    response = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    if status != 400:
        return None
    message, param = _error_message(exc)
    if param == "temperature" or _REFUSAL_RE.search(message):
        return message
    return None


def _host(base_url: Optional[str]) -> str:
    try:
        return (urlparse(base_url or "").hostname or "").lower()
    except ValueError:
        logger.debug("summarizer base URL %r does not parse", base_url, exc_info=True)
        return ""


def _chat_token_limit_key(base_url: Optional[str]) -> str:
    """``max_completion_tokens`` for OpenAI and Azure OpenAI, whose reasoning
    models reject ``max_tokens``; ``max_tokens`` for every other server."""
    host = _host(base_url)
    if host == "api.openai.com" or host.endswith(".openai.azure.com"):
        return "max_completion_tokens"
    return "max_tokens"


# ---------------------------------------------------------------------------
# Truncation (jdoc#240)
# ---------------------------------------------------------------------------

#: ``(provider, endpoint, model)`` whose answers ran out of output budget and
#: then finished on the retry shape. Later batches for it start that way, so
#: a thinking model is not charged two requests per batch. Recorded only after
#: a retry FINISHED. Process memory only.
_TRUNCATION_RETRY_FIRST: set = set()
_TRUNCATION_RETRY_FIRST_LOCK = threading.Lock()

#: The thinking setting a truncation retry sends to an Anthropic endpoint.
_THINKING_OFF = {"type": "disabled"}


def _retry_first(key: tuple) -> bool:
    with _TRUNCATION_RETRY_FIRST_LOCK:
        return key in _TRUNCATION_RETRY_FIRST


def _remember_retry_first(key: tuple) -> None:
    with _TRUNCATION_RETRY_FIRST_LOCK:
        new = key not in _TRUNCATION_RETRY_FIRST
        _TRUNCATION_RETRY_FIRST.add(key)
    if new:
        logger.warning(
            "summarizer model %s ran out of output budget mid-answer; the retry with "
            "more room finished, so later batches for it are sent that way for the "
            "rest of this process",
            key[2],
        )


#: ``(provider, endpoint, model)`` whose retry with more room failed or was
#: cut off again. Later batches for it are not retried, so an endpoint that
#: rejects the retry shape costs one extra request per process, never one per
#: batch. Process memory only.
_TRUNCATION_RETRY_FUTILE: set = set()


def _retry_futile(key: tuple) -> bool:
    with _TRUNCATION_RETRY_FIRST_LOCK:
        return key in _TRUNCATION_RETRY_FUTILE


def _remember_retry_futile(key: tuple, why: str) -> None:
    with _TRUNCATION_RETRY_FIRST_LOCK:
        new = key not in _TRUNCATION_RETRY_FUTILE
        _TRUNCATION_RETRY_FUTILE.add(key)
    if new:
        logger.warning(
            "summarizer model %s ran out of output budget mid-answer and the retry "
            "with more room did not help (%s); later cut-off batches for it are not "
            "retried for the rest of this process",
            key[2], why[:200],
        )


def _is_transient(exc: BaseException) -> bool:
    """A failure that says nothing about the retry's shape: a rate limit, a
    server error, a timeout or a dropped connection. Such a failed retry does
    not mark the model as not helped by retrying."""
    response = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    if isinstance(status, int) and (status == 429 or status >= 500):
        return True
    name = type(exc).__name__.lower()
    return "timeout" in name or "connect" in name


def _drop_partial_tail(text: str) -> str:
    """*text* without its last line: an answer cut at the output limit ends
    mid-sentence, and that line must not be kept as a summary."""
    body = text.rstrip()
    cut = body.rfind("\n")
    return body[:cut] if cut >= 0 else ""


def _anthropic_answer(response) -> tuple:
    """``(text, truncated)`` from a Messages API response.

    Text is read from blocks whose type is ``text``: with thinking on, the
    first block is a thinking block with no text. An answer cut at the output
    limit may carry no text at all; that is an empty truncated answer.
    """
    truncated = getattr(response, "stop_reason", None) == "max_tokens"
    parts = []
    for block in getattr(response, "content", None) or []:
        kind = getattr(block, "type", None)
        if isinstance(kind, str) and kind != "text":
            continue
        text = getattr(block, "text", None)
        if isinstance(text, str):
            parts.append(text)
    if not parts and not truncated:
        raise ValueError("Anthropic response carried no text block")
    return "\n".join(parts), truncated


def _gemini_truncated(response) -> bool:
    """Whether a Gemini answer stopped at its output limit (``MAX_TOKENS``)."""
    try:
        reason = response.candidates[0].finish_reason
    except (AttributeError, IndexError, TypeError):
        logger.debug("Gemini response carried no finish_reason", exc_info=True)
        return False
    return getattr(reason, "name", reason) in ("MAX_TOKENS", 2)


# ---------------------------------------------------------------------------
# Base class + provider implementations
# ---------------------------------------------------------------------------

class _BaseSummarizer:
    """Base for all AI summarizer providers."""

    max_tokens_per_batch: int = 600
    #: Whether a cut-off answer is worth a second request with more room.
    #: False where no output limit is sent, so the retry would repeat it.
    _retries_with_room: bool = True

    def summarize_batch(self, sections: list, batch_size: int = 8) -> list:
        """Summarize sections that don't yet have summaries."""
        self._graded_batches = 0
        self._truncated_batches = 0
        self._truncated_after_retry = 0
        to_summarize = [s for s in sections if not s.summary]
        for i in range(0, len(to_summarize), batch_size):
            batch = to_summarize[i:i + batch_size]
            self._summarize_one_batch(batch)
        if self._truncated_batches:
            logger.warning(
                "AI summarizer answers were cut off at the output limit in %d of %d "
                "batches (%d of them after a retry with more room); their unfinished "
                "sections fell back to the title. Disable thinking "
                "(JDOCMUNCH_SUMMARIZER_EXTRA_BODY) or use a model that does not "
                "reason by default.",
                self._truncated_batches, self._graded_batches, self._truncated_after_retry,
            )
        return sections

    def _summarize_one_batch(self, batch: list):
        prompt = _build_prompt(batch)
        try:
            text, truncated, retried = self._answer(prompt)
            if truncated:
                text = _drop_partial_tail(text)
            summaries = _parse_response(text, len(batch))
        except Exception as exc:
            # The type and the head of the message only: an API error's text
            # can carry the response body, which may echo the documents.
            logger.warning(
                "AI summarization failed, falling back to section titles: %s: %s",
                type(exc).__name__, str(exc)[:200],
            )
            for sec in batch:
                if not sec.summary:
                    sec.summary = title_fallback(sec)
            return
        self._graded_batches = getattr(self, "_graded_batches", 0) + 1
        if truncated:
            self._truncated_batches = getattr(self, "_truncated_batches", 0) + 1
            if retried:
                self._truncated_after_retry = getattr(self, "_truncated_after_retry", 0) + 1
        for sec, summary in zip(batch, summaries):
            sec.summary = summary if summary else title_fallback(sec)

    def _refusal_key(self) -> tuple:
        return (type(self).__name__, getattr(self, "base_url", None) or "", getattr(self, "model", ""))

    def _answer(self, prompt: str) -> tuple:
        """``(text, truncated, retried)``. A cut-off answer is retried once
        with room to finish; a failed retry keeps the first answer."""
        key = self._refusal_key()
        roomy = self._retries_with_room and _retry_first(key)
        text, truncated = self._ask(prompt, roomy)
        retried = roomy
        if truncated and not roomy and self._retries_with_room and not _retry_futile(key):
            try:
                retry_text, retry_truncated = self._ask(prompt, True)
            except Exception as exc:
                logger.debug("retry of a cut-off summarizer batch failed", exc_info=True)
                if not _is_transient(exc):
                    _remember_retry_futile(key, f"the retry failed: {exc}")
            else:
                retried = True
                text, truncated = retry_text, retry_truncated
                if truncated:
                    _remember_retry_futile(key, "the retry was cut off too")
                else:
                    _remember_retry_first(key)
        return text, truncated, retried

    def _ask(self, prompt: str, roomy: bool) -> tuple:
        """One request, retried once without temperature if it was refused."""
        key = self._refusal_key()
        temperature = _resolve_temperature()
        send = temperature is not None and not _temperature_refused(key)
        try:
            return self._request(prompt, temperature if send else None, roomy)
        except Exception as exc:
            reason = _rejects_temperature(exc) if send else None
            if not reason:
                raise
            result = self._request(prompt, None, roomy)
            _remember_temperature_refused(key, reason)
            return result

    def _request(self, prompt: str, temperature: Optional[float], roomy: bool) -> tuple:
        """Send *prompt*; return ``(text, truncated)``. Subclasses override."""
        raise NotImplementedError

    def _call_api(self, prompt: str) -> str:
        """Send prompt to AI and return raw text (the default request)."""
        return self._request(prompt, _resolve_temperature(), False)[0]


class _AnthropicSummarizer(_BaseSummarizer):
    """AI summarization via Anthropic Claude Haiku."""

    model = "claude-haiku-4-5-20251001"
    base_url = ""

    def __init__(self):
        from anthropic import Anthropic
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise ValueError("No ANTHROPIC_API_KEY")
        self._client = Anthropic(api_key=api_key)

    def _request(self, prompt: str, temperature: Optional[float], roomy: bool) -> tuple:
        extra = _resolve_extra_body()
        kwargs = {
            "model": self.model,
            "max_tokens": self.max_tokens_per_batch * (2 if roomy else 1),
            "messages": [{"role": "user", "content": prompt}],
        }
        if temperature is not None:
            kwargs["temperature"] = temperature
        if roomy and "thinking" not in extra:
            # Through extra_body, not the SDK's ``thinking`` keyword: the
            # floor (anthropic>=0.40) predates that keyword, and an SDK
            # without it raises TypeError before sending anything.
            extra = {**extra, "thinking": dict(_THINKING_OFF)}
        if extra:
            kwargs["extra_body"] = extra
        return _anthropic_answer(self._client.messages.create(**kwargs))


class _GeminiSummarizer(_BaseSummarizer):
    """AI summarization via Google Gemini Flash."""

    model = "gemini-2.0-flash"
    _retries_with_room = False  # no output limit is sent

    def __init__(self):
        import google.generativeai as genai
        api_key = os.environ.get("GOOGLE_API_KEY")
        if not api_key:
            raise ValueError("No GOOGLE_API_KEY")
        genai.configure(api_key=api_key)
        self._client = genai.GenerativeModel(self.model)

    def _request(self, prompt: str, temperature: Optional[float], roomy: bool) -> tuple:
        # This path has never sent a temperature or an output limit.
        response = self._client.generate_content(prompt)
        return response.text, _gemini_truncated(response)


class _OpenAICompatSummarizer(_BaseSummarizer):
    """AI summarization via any OpenAI-compatible API (OpenAI, MiniMax, GLM-5)."""

    def __init__(self, api_key: str, base_url: str, model: str):
        from openai import OpenAI
        self._client = OpenAI(api_key=api_key, base_url=base_url)
        self.model = model
        self.base_url = base_url

    def _request(self, prompt: str, temperature: Optional[float], roomy: bool) -> tuple:
        base_url = getattr(self, "base_url", None)
        extra = dict(_resolve_extra_body())
        key = _chat_token_limit_key(base_url)
        kwargs = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
        }
        # Naming the newer limit in the extra body is how a user behind a
        # gateway stops the older one a reasoning model rejects.
        if not (key == "max_tokens" and "max_completion_tokens" in extra):
            kwargs[key] = self.max_tokens_per_batch * (2 if roomy else 1)
        if temperature is not None:
            kwargs["temperature"] = temperature
        if roomy and _host(base_url) == "api.anthropic.com" and "thinking" not in extra:
            extra["thinking"] = dict(_THINKING_OFF)
        if extra:
            kwargs["extra_body"] = extra
        response = self._client.chat.completions.create(**kwargs)
        choice = response.choices[0]
        truncated = getattr(choice, "finish_reason", None) == "length"
        content = choice.message.content
        if isinstance(content, str):
            return content, truncated
        if content:
            logger.warning(
                "OpenAI-compatible summarizer returned non-string content; coercing to string",
                extra={"model": self.model, "content_type": type(content).__name__},
            )
            return str(content), truncated
        if not truncated:
            logger.warning(
                "OpenAI-compatible summarizer returned empty content; falling back to empty response",
                extra={"model": self.model},
            )
        return "", truncated


# ---------------------------------------------------------------------------
# Provider detection and factory
# ---------------------------------------------------------------------------

# Auto-detect key mapping: env var -> provider name
_AUTO_DETECT_ORDER = [
    ("ANTHROPIC_API_KEY", "anthropic"),
    ("GOOGLE_API_KEY", "gemini"),
    ("OPENAI_API_KEY", "openai"),
    ("MINIMAX_API_KEY", "minimax"),
    ("ZHIPUAI_API_KEY", "glm"),
]

_VALID_PROVIDERS = {"anthropic", "gemini", "openai", "minimax", "glm",
                    "openai-compatible", "none"}

# Providers that bill a remote cloud account per call. A bare env key for any of
# these must NEVER auto-enable summarization — that silently spends real money
# during indexing (a stray ANTHROPIC_API_KEY / OPENAI_API_KEY in the environment
# was doing exactly this). Every provider jDoc auto-detects is remote-cloud
# (its openai target is api.openai.com), so paid auto-select requires explicit
# opt-in. Naming the provider (JDOCMUNCH_SUMMARIZER_PROVIDER) is always honored.
_PAID_CLOUD_PROVIDERS = frozenset({"anthropic", "gemini", "openai", "minimax", "glm"})
_WARNED_SUPPRESSED_PAID: set = set()


def _paid_summaries_allowed() -> bool:
    """Whether the user explicitly opted in to paid-cloud auto-summaries.

    Off by default: an ambient cloud API key never bills on its own. Turn on with
    JDOCMUNCH_ALLOW_PAID_SUMMARIES=1. Naming a provider explicitly
    (JDOCMUNCH_SUMMARIZER_PROVIDER) is always honored and does not need this.
    """
    return os.environ.get("JDOCMUNCH_ALLOW_PAID_SUMMARIES", "").strip().lower() in ("1", "true", "yes", "on")


def get_provider_name() -> Optional[str]:
    """Return the active summarizer provider name, or None if disabled.

    Priority: explicit JDOCMUNCH_SUMMARIZER_PROVIDER env var > auto-detect.
    Auto-detect order: a configured self-hosted openai-compatible target first
    (jdoc#112 — it is free and local, so it outranks every cloud key), then
    Anthropic > Gemini > OpenAI > MiniMax > GLM-5.

    Auto-detect NEVER selects a paid cloud provider from a bare env key unless
    JDOCMUNCH_ALLOW_PAID_SUMMARIES is set — a stray cloud key must not silently
    bill during indexing. Naming the provider explicitly bypasses this.
    """
    explicit = os.environ.get("JDOCMUNCH_SUMMARIZER_PROVIDER", "").lower().strip()
    if explicit in _VALID_PROVIDERS:
        return None if explicit == "none" else explicit

    # jdoc#112: a configured local target wins over every cloud key. It costs
    # nothing and sends nothing off the machine, so preferring it is strictly
    # safer than falling through to a billed remote one.
    if _openai_compat_summarizer_configured():
        return "openai-compatible"

    allow_paid = _paid_summaries_allowed()
    for env_var, name in _AUTO_DETECT_ORDER:
        if not os.environ.get(env_var):
            continue
        if not allow_paid and name in _PAID_CLOUD_PROVIDERS:
            if name not in _WARNED_SUPPRESSED_PAID:
                _WARNED_SUPPRESSED_PAID.add(name)
                logger.warning(
                    "%s is set but paid-cloud AI summaries are opt-in — NOT billing "
                    "%s automatically. To enable, set JDOCMUNCH_SUMMARIZER_PROVIDER=%s "
                    "(or JDOCMUNCH_ALLOW_PAID_SUMMARIES=1). Indexing continues with "
                    "signature/heuristic summaries.",
                    env_var, name, name,
                )
            continue
        return name
    return None


def _summarizer_url() -> str:
    return os.environ.get("JDOCMUNCH_SUMMARIZER_URL", "").strip()


def _summarizer_model() -> str:
    return os.environ.get("JDOCMUNCH_SUMMARIZER_MODEL", "").strip()


def _openai_compat_summarizer_configured() -> bool:
    """Both URL and model must be set (jdoc#112).

    Mirrors the embedding side's rule. Requiring an explicit endpoint AND model
    is what makes this safe to auto-select: it cannot be reached by an ambient
    key the way a cloud provider can, so it is deliberately NOT in
    `_PAID_CLOUD_PROVIDERS` — configuring it IS the opt-in.
    """
    return bool(_summarizer_url() and _summarizer_model())


def _make_openai_compat_summarizer():
    """Build the self-hosted summarizer, or fail with a message that says why.

    ⚠ Naming the provider explicitly bypasses the configured-check in
    `get_provider_name`, so this is where a half-configured setup surfaces.
    Constructing with an empty base_url would instead fail later, mid-index,
    as an opaque connection error. `_create_summarizer` catches this, logs it,
    and continues with heuristic summaries.
    """
    url, model = _summarizer_url(), _summarizer_model()
    missing = [n for n, v in (("JDOCMUNCH_SUMMARIZER_URL", url),
                              ("JDOCMUNCH_SUMMARIZER_MODEL", model)) if not v]
    if missing:
        raise ValueError(
            "summarizer provider 'openai-compatible' needs " + " and ".join(missing)
            + " (e.g. JDOCMUNCH_SUMMARIZER_URL=http://localhost:11434/v1)"
        )
    return _OpenAICompatSummarizer(
        # Local runtimes usually ignore the key but the client requires one.
        api_key=os.environ.get("JDOCMUNCH_SUMMARIZER_API_KEY", "").strip() or "local",
        base_url=url,
        model=model,
    )


def _make_openai_compat(env_var: str, base_url: str, model: str):
    """Factory helper for OpenAI-compatible providers."""
    api_key = os.environ.get(env_var)
    if not api_key:
        raise ValueError(f"No {env_var}")
    return _OpenAICompatSummarizer(api_key=api_key, base_url=base_url, model=model)


_PROVIDERS = {
    "anthropic": lambda: _AnthropicSummarizer(),
    "gemini": lambda: _GeminiSummarizer(),
    "openai": lambda: _make_openai_compat("OPENAI_API_KEY", "https://api.openai.com/v1", "gpt-4o-mini"),
    "minimax": lambda: _make_openai_compat("MINIMAX_API_KEY", "https://api.minimax.io/v1", "minimax-m2.7"),
    "glm": lambda: _make_openai_compat("ZHIPUAI_API_KEY", "https://api.z.ai/api/paas/v4/", "glm-5"),
    # jdoc#112: a self-hosted target (Ollama, llama.cpp, vLLM, LM Studio). The
    # client machinery already existed — `_make_openai_compat` serves openai,
    # minimax and glm — only a configurable endpoint was missing, so a private
    # corpus could have summaries or privacy but not both.
    "openai-compatible": lambda: _make_openai_compat_summarizer(),
}


def _create_summarizer() -> Optional[_BaseSummarizer]:
    """Return the appropriate summarizer instance, or None."""
    name = get_provider_name()
    if name and name in _PROVIDERS:
        try:
            return _PROVIDERS[name]()
        except Exception as exc:
            logger.warning(
                "Failed to initialize summarizer provider; AI summaries disabled for this run",
                extra={"provider": name, "error": type(exc).__name__, "detail": str(exc)},
            )
            return None
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def summarize_sections(sections: list, use_ai: bool = True) -> list:
    """Three-tier summarization for doc sections.

    Tier 1: Heading text (always free — used as initial summary)
    Tier 2: AI batch summarization (Claude Haiku, Gemini Flash, OpenAI, MiniMax, GLM-5)
    Tier 3: title_fallback (always works)
    """
    # Tier 1: seed summary from heading
    for sec in sections:
        if not sec.summary:
            sec.summary = heading_summary(sec)

    # Tier 2: AI for sections where heading is short/uninformative
    if use_ai:
        needs_ai = [s for s in sections if len(s.summary) < 20 and s.content]
        if needs_ai:
            summarizer = _create_summarizer()
            if summarizer:
                # Temporarily clear summaries so batch_summarize processes them
                for sec in needs_ai:
                    sec.summary = ""
                summarizer.summarize_batch(needs_ai)

    # Tier 3: fallback for any still missing
    for sec in sections:
        if not sec.summary:
            sec.summary = title_fallback(sec)

    return sections


# ---------------------------------------------------------------------------
# Backward compatibility
# ---------------------------------------------------------------------------

BatchSummarizer = _AnthropicSummarizer
GeminiBatchSummarizer = _GeminiSummarizer
