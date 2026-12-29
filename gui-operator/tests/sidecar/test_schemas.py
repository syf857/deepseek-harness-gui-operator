from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMAS = Path(__file__).resolve().parents[2] / "schemas"


def load(name: str):
    return json.loads((SCHEMAS / name).read_text())


def test_contract_schemas_and_fixtures_are_parseable_and_consistent():
    action = load("gui.action.v0.json")
    branches = action["oneOf"]
    assert [branch["properties"]["type"]["const"] for branch in branches] == [
        "move", "click", "type", "key", "wait", "note", "finish",
        "drag", "scroll", "paste", "zoom", "ask_user",
    ]
    assert len(branches) == 12
    observation = load("gui.observation.v0.json")
    assert observation["properties"]["visual_purity"]["enum"] == ["P0", "P1"]
    assert observation["properties"]["slots"]["maxItems"] == 2
    view = load("gui.view.v0.json")
    assert view["properties"]["transform"]["properties"]["rotation_degrees"]["enum"] == [0, 90, 180, 270]
    sensor = load("gui.sensor.v0.json")
    assert sensor["properties"]["max_visual_purity"]["enum"] == ["P0", "P1"]
    run_profile = load("gui.run-profile.v0.json")
    assert "display" in run_profile["properties"]
    assert "schemas" in run_profile["properties"]
    for fixture in ("fixtures/views/geometry-100.json", "fixtures/views/geometry-125-crop.json", "fixtures/views/geometry-150-letterbox.json", "fixtures/views/geometry-rotation-90.json"):
        load(fixture)
    for fixture in ("fixtures/frames/frozen-seq-0001.json", "fixtures/frames/unstable-timeout.json", "fixtures/ocr/ocr-basic.json"):
        load(fixture)
    errors = load("gui.errors.v0.json")
    codes = set(errors["properties"]["code"]["enum"])
    fixture_error = load("fixtures/error-outcome-unknown.json")
    assert fixture_error["code"] in codes
    assert fixture_error["zero_input_required"] is False
    fixture_observation = load("fixtures/observation-raw-p0.json")
    assert fixture_observation["sources"] == ["SCREEN_RAW"]
    assert fixture_observation["visual_purity"] == "P0"
    Draft202012Validator(observation).validate(fixture_observation)
    intents = load("fixtures/action-intents.v0.json")
    assert intents["normal_success"][0] == "RECEIVED"
    assert intents["normal_success"][-1] == "RESULT_RECORDED"
    assert set(intents["terminal"]) == {
        "RESULT_RECORDED", "DENIED", "FAILED_BEFORE_DISPATCH", "OUTCOME_UNKNOWN"
    }
    audit = load("fixtures/audit-action.json")
    assert audit["schema_version"] == "gui.audit/v0"
    assert audit["action"]["type"] == "click"
    assert audit["visual_purity"] == "P0"
