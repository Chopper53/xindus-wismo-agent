"""Gemini calls are bounded: a per-attempt timeout, retries on transient errors, and a total deadline."""

from types import SimpleNamespace as NS

import httpx
import pytest
from google.genai import errors

from wismo.agent import gemini_agent as ga
from wismo.agent.base import AgentError


class FakeModels:
    def __init__(self, outcomes):
        self.outcomes, self.timeouts = list(outcomes), []

    def generate_content(self, model, contents, config):
        self.timeouts.append(config.http_options.timeout)
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def agent(outcomes):
    models = FakeModels(outcomes)
    return ga.GeminiAgent(client=NS(models=models)), models


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(ga.time, "sleep", lambda s: None)


def api_error(code):
    return errors.APIError(code, {"error": {"code": code, "message": "x", "status": "X"}})


def test_every_attempt_has_a_timeout():
    a, models = agent(["ok"])
    assert a._generate([]) == "ok"
    assert models.timeouts == [ga.ATTEMPT_TIMEOUT_S * 1000]


def test_timeout_then_success_is_retried():
    a, models = agent([httpx.ReadTimeout("silent server"), api_error(503), "ok"])
    assert a._generate([]) == "ok"
    assert len(models.timeouts) == 3


def test_real_sdk_timeout_type_is_retried():
    import httpx2  # what google-genai 3.x actually raises on a timeout (checked against the live API)
    a, models = agent([httpx2.ConnectTimeout("t"), "ok"])
    assert a._generate([]) == "ok"


def test_gives_up_after_max_retries():
    a, models = agent([httpx.ReadTimeout("t")] * (ga.MAX_RETRIES + 2))
    with pytest.raises(AgentError, match="no answer after 4 attempt"):
        a._generate([])
    assert len(models.timeouts) == ga.MAX_RETRIES + 1


def test_bad_request_is_not_retried():
    a, models = agent([api_error(400), "ok"])
    with pytest.raises(AgentError):
        a._generate([])
    assert len(models.timeouts) == 1


def test_total_deadline_caps_the_wait(monkeypatch):
    clock = iter([0, 0, 300, 300, 325, 325])  # 325 s used: under MIN_ATTEMPT_S left, so no further attempt
    monkeypatch.setattr(ga.time, "monotonic", lambda: next(clock))
    a, models = agent([httpx.ConnectTimeout("t")] * 4)
    with pytest.raises(AgentError):
        a._generate([])
    assert models.timeouts[0] == ga.ATTEMPT_TIMEOUT_S * 1000
    assert models.timeouts[1] == (ga.TOTAL_WAIT_S - 300) * 1000  # the last attempt only gets what is left
    assert len(models.timeouts) == 2


def test_daily_quota_gives_up_at_once():
    quota = errors.APIError(429, {"error": {"code": 429, "message": "per day", "status": "RESOURCE_EXHAUSTED",
                                            "details": [{"retryDelay": "70598s"}]}})
    a, models = agent([quota, "ok"])
    with pytest.raises(AgentError, match="asks to wait"):
        a._generate([])
    assert len(models.timeouts) == 1
