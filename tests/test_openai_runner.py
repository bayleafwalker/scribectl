"""OpenAIRunner against a stubbed endpoint: cut-off answers and HTTP errors."""

import io
import json
import urllib.error
import urllib.request

import pytest

from scribedispatch import DispatchError
from scribedispatch.runner import OpenAIRunner


def answer(monkeypatch, **choice):
    body = {"choices": [{"message": {"content": " a draft "}, **choice}]}
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *a, **k: io.BytesIO(json.dumps(body).encode()))


def runner(**kw):
    return OpenAIRunner("http://writer.invalid", "stub", **kw)


def test_cut_off_answer_is_refused(monkeypatch):
    answer(monkeypatch, finish_reason="length")
    with pytest.raises(DispatchError, match="cut off.*shorten the scope of the card"):
        runner().generate("body_fill", "p")


@pytest.mark.parametrize("choice", [{}, {"finish_reason": "stop"}])
def test_complete_or_unmarked_answer_is_accepted(monkeypatch, choice):
    answer(monkeypatch, **choice)
    assert runner().generate("body_fill", "p") == "a draft"


def test_http_error_quotes_the_server_without_the_key(monkeypatch):
    key = "sk-test-not-a-real-key"
    reply = f"maximum context length is 7168 tokens (Bearer {key}) " + "x" * 400 + "TAIL"

    def refuse(req, **kw):
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", req.headers,
                                     io.BytesIO(reply.encode()))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(DispatchError) as err:
        runner(api_key=key).generate("body_fill", "p")

    message = str(err.value)
    assert "HTTP Error 400" in message and "maximum context length is 7168" in message
    assert key not in message and "TAIL" not in message
