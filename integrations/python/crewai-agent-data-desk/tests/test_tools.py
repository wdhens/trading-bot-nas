from agent_data_desk import DataDeskClient
from crewai_agent_data_desk import get_tools


def test_tools_have_schemas_and_run(monkeypatch):
    monkeypatch.setattr(DataDeskClient, "get", lambda self, path, params: {"data": {"path": path, **params}})
    tools = {t.name: t for t in get_tools()}
    assert len(tools) == 11
    pool = tools["liquidity_pool_check"]
    assert pool.args_schema.model_json_schema()["required"] == ["pool"]
    assert '"pool":"ETH-USDC"' in pool.run(pool="ETH-USDC", range_pct=10)


def test_requests_are_labelled(monkeypatch):
    seen = []
    monkeypatch.setattr(DataDeskClient, "get", lambda self, path, params: seen.append(self._user_agent) or {})
    {t.name: t for t in get_tools()}["crypto_event_risk"].run()
    assert seen[0].startswith("add-crewai/")
