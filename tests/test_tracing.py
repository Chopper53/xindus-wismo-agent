"""Observability must never break the product: with Langfuse down, enquiries still get answered."""

from wismo import tracing
from wismo.domain import Action
from wismo.pipeline import Pipeline


class Down:
    def __getattr__(self, _):
        raise ConnectionError("langfuse unreachable")


def test_pipeline_survives_langfuse_outage(monkeypatch):
    monkeypatch.setattr(tracing, "ENABLED", True)
    monkeypatch.setattr(tracing, "get_client", lambda: Down(), raising=False)
    monkeypatch.setattr(tracing, "propagate_attributes", lambda **_: Down().x, raising=False)
    tracing._project_url.cache_clear()
    result = Pipeline(offline=True).handle("where is XD-10006")
    tracing._project_url.cache_clear()
    assert result.decision.action is Action.AUTO_SEND
    assert result.trace_url is None
