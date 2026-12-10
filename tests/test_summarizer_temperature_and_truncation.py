"""jdoc#240: summaries from a model that refuses temperature or runs out of room.

Reported by @BaGRoS. Pointed at Claude Haiku 5.5, the summarizer sent
``temperature=0.0`` on both the Anthropic and the OpenAI-compatible paths, the
model refused it, and every batch fell back to the section title with nothing
in the log: ``_summarize_one_batch`` caught the error and logged none. The
same report found answers cut off at the output limit on many batches, read as
complete, with the cut line kept as a summary.

The default request is unchanged: 0.0 is sent and the budget is 600. A request
refused because of ``temperature`` is retried once without it, and the model
is remembered only after that retry succeeds. ``JDOCMUNCH_SUMMARIZER_TEMPERATURE``
sets the value (``null`` never sends one). ``JDOCMUNCH_SUMMARIZER_EXTRA_BODY``
adds request fields. An answer cut at the output limit is retried once with
room to finish, and a batch still cut drops its partial last line and is
counted in a warning. This mirrors jcodemunch-mcp #1722, #1723 and its
truncation fix.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from jdocmunch_mcp.summarizer import batch_summarize as bs


_REMEMBERED = (
    "_TEMPERATURE_REFUSED",
    "_TRUNCATION_RETRY_FIRST",
    "_TRUNCATION_RETRY_FUTILE",
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for var in ("JDOCMUNCH_SUMMARIZER_TEMPERATURE", "JDOCMUNCH_SUMMARIZER_EXTRA_BODY"):
        monkeypatch.delenv(var, raising=False)
    for name in _REMEMBERED:
        getattr(bs, name, set()).clear()
    yield
    for name in _REMEMBERED:
        getattr(bs, name, set()).clear()


def _sections(n: int = 2):
    return [
        SimpleNamespace(title=f"T{i}", content=f"body {i}", summary="", level=1)
        for i in range(1, n + 1)
    ]


_CUT = "1. Explains installation.\n2. Describes the confi"
_WHOLE = "1. Explains installation.\n2. Describes the config file."
_TYPEERROR = TypeError(
    "Messages.create() got an unexpected keyword argument 'temperature'"
)


class _BadRequest(Exception):
    """The shape both SDKs give a 400: ``status_code`` and a parsed ``body``."""

    status_code = 400

    def __init__(self, message: str, param: str | None = None):
        super().__init__(message)
        self.body = {"error": {"message": message, "param": param}}


def _message(text: str, stop_reason: str = "end_turn", thinking_first: bool = False):
    blocks = [SimpleNamespace(type="text", text=text)]
    if thinking_first:
        blocks.insert(0, SimpleNamespace(type="thinking", thinking="Let me think."))
    return SimpleNamespace(content=blocks, stop_reason=stop_reason)


def _queue(replies):
    replies = list(replies)

    def call(**kw):
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            return reply(**kw)
        return reply

    return call


def _anthropic(*replies):
    s = bs._AnthropicSummarizer.__new__(bs._AnthropicSummarizer)
    s._client = MagicMock()
    s._client.messages.create.side_effect = _queue(replies or [_message(_WHOLE)])
    return s


def _calls(s):
    return [c.kwargs for c in s._client.messages.create.call_args_list]


def _chat(text: str, finish: str = "stop"):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=finish)
        ]
    )


def _openai(base_url: str, *replies, model: str = "claude-haiku-5-5"):
    s = bs._OpenAICompatSummarizer.__new__(bs._OpenAICompatSummarizer)
    s._client = MagicMock()
    s._client.chat.completions.create.side_effect = _queue(replies or [_chat(_WHOLE)])
    s.model = model
    s.base_url = base_url
    return s


def _ocalls(s):
    return [c.kwargs for c in s._client.chat.completions.create.call_args_list]


# --- temperature (#1722 / #1723 port) ---------------------------------------


def test_the_default_anthropic_request_is_unchanged():
    s = _anthropic()
    secs = _sections()
    s.summarize_batch(secs)
    (call,) = _calls(s)
    assert call["temperature"] == 0.0
    assert call["max_tokens"] == 600
    assert "thinking" not in call and "extra_body" not in call
    assert [x.summary for x in secs] == [
        "Explains installation.",
        "Describes the config file.",
    ]


def test_the_default_openai_request_is_unchanged():
    s = _openai("http://localhost:11434/v1")
    s.summarize_batch(_sections())
    (call,) = _ocalls(s)
    assert call["temperature"] == 0.0
    assert call["max_tokens"] == 600
    assert "extra_body" not in call


def test_a_configured_temperature_is_sent(monkeypatch):
    monkeypatch.setenv("JDOCMUNCH_SUMMARIZER_TEMPERATURE", "0.3")
    s = _anthropic()
    s.summarize_batch(_sections())
    assert _calls(s)[0]["temperature"] == 0.3


@pytest.mark.parametrize("value", ["null", "none", "NULL"])
def test_null_never_sends_one(monkeypatch, value):
    monkeypatch.setenv("JDOCMUNCH_SUMMARIZER_TEMPERATURE", value)
    s = _anthropic()
    s.summarize_batch(_sections())
    assert "temperature" not in _calls(s)[0]


@pytest.mark.parametrize(
    "error", [_TYPEERROR, _BadRequest("`temperature` is deprecated for this model.")]
)
def test_a_refused_temperature_is_retried_once_and_remembered(error):
    def create(**kw):
        if "temperature" in kw:
            raise error
        return _message(_WHOLE)

    s = _anthropic(create)
    secs = _sections()
    s.summarize_batch(secs)
    first, retry = _calls(s)
    assert "temperature" in first and "temperature" not in retry
    assert secs[0].summary == "Explains installation."
    s._client.messages.create.reset_mock()
    s.summarize_batch(_sections())
    (only,) = _calls(s)
    assert "temperature" not in only


def test_an_openai_400_with_param_temperature_is_retried():
    def create(**kw):
        if "temperature" in kw:
            raise _BadRequest("Unsupported value", param="temperature")
        return _chat(_WHOLE)

    s = _openai("https://api.openai.com/v1", create)
    secs = _sections()
    s.summarize_batch(secs)
    assert len(_ocalls(s)) == 2
    assert secs[1].summary == "Describes the config file."


def test_any_other_failure_is_not_retried_and_is_logged(caplog):
    caplog.set_level(logging.WARNING, logger=bs.logger.name)
    s = _anthropic(_BadRequest("context length exceeded"))
    secs = _sections()
    s.summarize_batch(secs)
    assert len(_calls(s)) == 1
    assert secs[0].summary == bs.title_fallback(secs[0])
    assert not bs._TEMPERATURE_REFUSED
    assert any("context length exceeded" in r.getMessage() for r in caplog.records)


def test_an_echoed_prompt_naming_temperature_is_not_a_refusal():
    s = _anthropic(
        _BadRequest("Bad request: the section says temperature is 20 degrees")
    )
    s.summarize_batch(_sections())
    assert len(_calls(s)) == 1


def test_nothing_is_remembered_when_the_retry_also_fails():
    s = _anthropic(_TYPEERROR, RuntimeError("down"))
    s.summarize_batch(_sections())
    assert not bs._TEMPERATURE_REFUSED


@pytest.mark.parametrize(
    ("base_url", "key"),
    [
        ("https://api.openai.com/v1", "max_completion_tokens"),
        ("https://my-resource.openai.azure.com/openai/v1", "max_completion_tokens"),
        ("http://localhost:11434/v1", "max_tokens"),
        ("https://api.minimax.io/v1", "max_tokens"),
    ],
)
def test_the_chat_token_limit_key_is_the_one_the_endpoint_accepts(base_url, key):
    s = _openai(base_url)
    s.summarize_batch(_sections())
    (call,) = _ocalls(s)
    assert call[key] == 600
    assert not ({"max_tokens", "max_completion_tokens"} - {key}) & set(call)


def test_extra_body_is_sent_on_both_paths(monkeypatch):
    monkeypatch.setenv(
        "JDOCMUNCH_SUMMARIZER_EXTRA_BODY", '{"thinking": {"type": "disabled"}}'
    )
    a = _anthropic()
    a.summarize_batch(_sections())
    o = _openai("https://gateway.example.com/v1")
    o.summarize_batch(_sections())
    assert _calls(a)[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert _ocalls(o)[0]["extra_body"] == {"thinking": {"type": "disabled"}}


def test_naming_max_completion_tokens_in_extra_body_stops_max_tokens(monkeypatch):
    monkeypatch.setenv(
        "JDOCMUNCH_SUMMARIZER_EXTRA_BODY", '{"max_completion_tokens": 800}'
    )
    s = _openai("https://gateway.example.com/v1")
    s.summarize_batch(_sections())
    (call,) = _ocalls(s)
    assert "max_tokens" not in call
    assert call["extra_body"] == {"max_completion_tokens": 800}


@pytest.mark.parametrize("raw", ["not json", "[1, 2]"])
def test_a_bad_extra_body_is_ignored_with_a_warning(monkeypatch, caplog, raw):
    monkeypatch.setenv("JDOCMUNCH_SUMMARIZER_EXTRA_BODY", raw)
    caplog.set_level(logging.WARNING, logger=bs.logger.name)
    s = _anthropic()
    s.summarize_batch(_sections())
    assert "extra_body" not in _calls(s)[0]
    assert any(
        "JDOCMUNCH_SUMMARIZER_EXTRA_BODY" in r.getMessage() for r in caplog.records
    )


# --- truncation ---------------------------------------------------------------


def test_a_cut_off_answer_is_retried_with_thinking_off_and_twice_the_budget():
    s = _anthropic(_message(_CUT, "max_tokens"), _message(_WHOLE))
    secs = _sections()
    s.summarize_batch(secs)
    first, retry = _calls(s)
    assert "extra_body" not in first
    assert retry["extra_body"] == {"thinking": {"type": "disabled"}}
    assert retry["max_tokens"] == 1200
    assert [x.summary for x in secs] == [
        "Explains installation.",
        "Describes the config file.",
    ]


def test_a_retry_that_finished_is_remembered_for_that_model():
    s = _anthropic(_message(_CUT, "max_tokens"), _message(_WHOLE))
    s.summarize_batch(_sections())
    s._client.messages.create.reset_mock()
    s._client.messages.create.side_effect = _queue([_message(_WHOLE)])
    s.summarize_batch(_sections())
    (only,) = _calls(s)
    assert (
        only["extra_body"] == {"thinking": {"type": "disabled"}}
        and only["max_tokens"] == 1200
    )


def test_a_batch_still_cut_off_drops_its_partial_line_and_is_warned(caplog):
    caplog.set_level(logging.WARNING, logger=bs.logger.name)
    s = _anthropic(_message(_CUT, "max_tokens"))
    secs = _sections(10)
    s.summarize_batch(secs)
    assert secs[0].summary == "Explains installation."
    assert secs[1].summary == bs.title_fallback(secs[1])
    warnings = [
        r.getMessage() for r in caplog.records if "output limit" in r.getMessage()
    ]
    assert (
        len(warnings) == 1 and "2 of 2 batches (1 of them after a retry" in warnings[0]
    )


def test_a_retry_that_raises_keeps_the_complete_lines():
    s = _anthropic(_message(_CUT, "max_tokens"), RuntimeError("boom"))
    secs = _sections()
    s.summarize_batch(secs)
    assert secs[0].summary == "Explains installation."
    assert secs[1].summary == bs.title_fallback(secs[1])


@pytest.mark.parametrize(
    "retry", [RuntimeError("thinking is not a valid argument"), "cut"]
)
def test_a_retry_that_did_not_help_is_not_repeated_on_later_batches(retry):
    retry_reply = _message(_CUT, "max_tokens") if retry == "cut" else retry
    s = _anthropic(_message(_CUT, "max_tokens"), retry_reply)
    s.summarize_batch(_sections())
    assert len(_calls(s)) == 2
    s._client.messages.create.reset_mock()
    s._client.messages.create.side_effect = _queue([_message(_CUT, "max_tokens")])
    s.summarize_batch(_sections())
    (only,) = _calls(s)
    assert "extra_body" not in only


def test_a_thinking_block_ahead_of_the_text_is_not_read_as_the_answer():
    s = _anthropic(_message(_WHOLE, thinking_first=True))
    secs = _sections()
    s.summarize_batch(secs)
    assert [x.summary for x in secs] == [
        "Explains installation.",
        "Describes the config file.",
    ]


def test_a_chat_answer_cut_at_length_is_retried_at_twice_the_budget():
    s = _openai("https://gateway.example.com/v1", _chat(_CUT, "length"), _chat(_WHOLE))
    secs = _sections()
    s.summarize_batch(secs)
    first, retry = _ocalls(s)
    assert first["max_tokens"] == 600 and retry["max_tokens"] == 1200
    assert "extra_body" not in retry
    assert secs[1].summary == "Describes the config file."


def test_the_anthropic_compatibility_endpoint_also_turns_thinking_off():
    s = _openai("https://api.anthropic.com/v1", _chat(_CUT, "length"), _chat(_WHOLE))
    s.summarize_batch(_sections())
    _, retry = _ocalls(s)
    assert retry["extra_body"] == {"thinking": {"type": "disabled"}}


def test_the_user_extra_body_wins_over_the_retry(monkeypatch):
    extra = (
        '{"thinking": {"type": "enabled", "budget_tokens": 1024}, "max_tokens": 4000}'
    )
    monkeypatch.setenv("JDOCMUNCH_SUMMARIZER_EXTRA_BODY", extra)
    s = _openai("https://api.anthropic.com/v1", _chat(_CUT, "length"), _chat(_WHOLE))
    s.summarize_batch(_sections())
    _, retry = _ocalls(s)
    assert retry["extra_body"]["thinking"]["type"] == "enabled"
    assert retry["extra_body"]["max_tokens"] == 4000


def test_a_gemini_answer_cut_at_max_tokens_drops_its_partial_line():
    s = bs._GeminiSummarizer.__new__(bs._GeminiSummarizer)
    s._client = MagicMock()
    s._client.generate_content.return_value = SimpleNamespace(
        text=_CUT,
        candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name="MAX_TOKENS"))],
    )
    secs = _sections()
    s.summarize_batch(secs)
    assert secs[0].summary == "Explains installation."
    assert secs[1].summary == bs.title_fallback(secs[1])


class _Overloaded(Exception):
    status_code = 529


@pytest.mark.parametrize(
    "error", [_Overloaded("overloaded"), TimeoutError("read timed out")]
)
def test_a_transient_retry_failure_does_not_stop_later_retries(error):
    s = _anthropic(_message(_CUT, "max_tokens"), error)
    s.summarize_batch(_sections())
    assert not bs._TRUNCATION_RETRY_FUTILE
    s._client.messages.create.reset_mock()
    s._client.messages.create.side_effect = _queue(
        [_message(_CUT, "max_tokens"), _message(_WHOLE)]
    )
    secs = _sections()
    s.summarize_batch(secs)
    assert len(_calls(s)) == 2
    assert secs[1].summary == "Describes the config file."


def test_an_openai_retry_that_was_cut_off_too_is_not_repeated():
    s = _openai("https://gateway.example.com/v1", _chat(_CUT, "length"))
    s.summarize_batch(_sections())
    assert len(_ocalls(s)) == 2
    s._client.chat.completions.create.reset_mock()
    s.summarize_batch(_sections())
    assert len(_ocalls(s)) == 1


def test_the_native_retry_works_on_an_sdk_without_the_thinking_keyword():
    """anthropic>=0.40 is the floor, and the ``thinking`` keyword came later."""

    def create(**kw):
        if "thinking" in kw:
            raise TypeError(
                "Messages.create() got an unexpected keyword argument 'thinking'"
            )
        return _message(_WHOLE) if "extra_body" in kw else _message(_CUT, "max_tokens")

    s = _anthropic(create)
    secs = _sections()
    s.summarize_batch(secs)
    assert secs[1].summary == "Describes the config file."


class _FlatBadRequest(Exception):
    """The openai SDK's 400: ``body`` is already the inner error object."""

    status_code = 400

    def __init__(self, message: str, param: str | None = None):
        super().__init__(message)
        self.body = {
            "message": message,
            "param": param,
            "type": "invalid_request_error",
        }


@pytest.mark.parametrize(
    "error",
    [
        _FlatBadRequest("Unsupported value", param="temperature"),
        _FlatBadRequest(
            "Unsupported parameter: 'temperature' is not supported with this model."
        ),
    ],
)
def test_an_openai_shaped_400_naming_temperature_is_retried(error):
    def create(**kw):
        if "temperature" in kw:
            raise error
        return _chat(_WHOLE)

    s = _openai("https://api.openai.com/v1", create)
    secs = _sections()
    s.summarize_batch(secs)
    assert len(_ocalls(s)) == 2
    assert secs[0].summary == "Explains installation."
