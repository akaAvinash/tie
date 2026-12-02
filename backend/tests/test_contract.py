from pathlib import Path

import pytest
import yaml
from openapi_schema_validator import OAS30Validator


@pytest.fixture(scope="module")
def snapshot_validator():
    contract_path = Path(__file__).resolve().parents[2] / "contracts" / "openapi.yaml"
    document = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    response = document["paths"]["/api/v1/snapshot"]["get"]["responses"]["200"]
    schema = response["content"]["application/json"]["schema"]
    return OAS30Validator(document).evolve(schema=schema)


SIGNAL = {
    "id": "fixture",
    "created_at": "2026-12-02T04:15:00Z",
    "direction": "WAIT",
    "outcome": "pending",
    "judge_status": "off",
    "reasons": [],
}
CONTRACT = {
    "symbol": "FIXTURE_CE",
    "expiry": "2026-12-08",
    "strike": 25000,
    "side": "CE",
    "quote_time": "2026-12-02T04:15:00Z",
    "score": 80,
}


@pytest.mark.parametrize(
    ("signal", "valid"),
    [
        pytest.param(None, True, id="null-signal"),
        pytest.param({**SIGNAL, "contract": None}, True, id="null-contract"),
        pytest.param({**SIGNAL, "contract": CONTRACT}, True, id="populated-contract"),
        pytest.param({}, False, id="empty-signal"),
        pytest.param({**SIGNAL, "contract": {}}, False, id="empty-contract"),
        pytest.param({**SIGNAL, "judge_status": False}, False, id="boolean-judge-status"),
    ],
)
def test_snapshot_signal_and_contract_match_openapi(snapshot_validator, signal, valid):
    snapshot = {
        "mode": "demo",
        "as_of": "2026-12-02T04:15:00Z",
        "stale": False,
        "direction": "WAIT",
        "candles": [],
        "candidates": [],
        "signal": signal,
    }

    assert snapshot_validator.is_valid(snapshot) is valid
