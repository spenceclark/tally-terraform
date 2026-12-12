"""The agent/app contract, checked offline.

The agent sees the JSON schemas in agent/tools/ (Terraform sends them to the platform). The app
validates what comes back with the Pydantic models in tally.models. Nothing at runtime keeps the two
in step, so this test does: every tool has a model, and they agree field by field, all the way down.
A change to one side without the other fails here, in the pull request, before anything is released.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from tally.client import TOOL_MODELS

ROOT = Path(__file__).resolve().parents[1]
TOOLS = {
    p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (ROOT / "agent/tools").glob("*.json")
}


def test_every_tool_has_a_model_and_every_model_a_tool() -> None:
    assert set(TOOLS) == set(TOOL_MODELS)
    for name, tool in TOOLS.items():
        assert tool["name"] == name


def _resolve(schema: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    """Follow $ref, and unwrap Optional (anyOf [X, null]) to X. Other unions (Decimal is
    number-or-string) are leaves."""
    if "$ref" in schema:
        return _resolve(defs[schema["$ref"].split("/")[-1]], defs)
    options = [s for s in schema.get("anyOf", []) if s.get("type") != "null"]
    if len(options) == 1:
        return _resolve(options[0], defs)
    return schema


def _compare(tool: dict[str, Any], model: dict[str, Any], defs: dict[str, Any], at: str) -> None:
    model = _resolve(model, defs)
    if tool.get("type") == "object":
        assert model.get("type") == "object", f"{at}: the model isn't an object"
        assert tool.get("additionalProperties") is False, f"{at}: tool allows extra properties"
        assert model.get("additionalProperties") is False, f"{at}: the model accepts extra fields"
        tool_props, model_props = set(tool["properties"]), set(model["properties"])
        assert tool_props == model_props, (
            f"{at}: tool {sorted(tool_props)} != model {sorted(model_props)}"
        )
        missing = set(model.get("required", [])) - set(tool.get("required", []))
        assert not missing, f"{at}: the model requires {sorted(missing)} but the tool doesn't"
        for key in tool_props:
            _compare(tool["properties"][key], model["properties"][key], defs, f"{at}.{key}")
    elif tool.get("type") == "array":
        assert model.get("type") == "array", f"{at}: the model isn't a list"
        _compare(tool["items"], model["items"], defs, f"{at}[]")


@pytest.mark.parametrize("name", sorted(TOOL_MODELS))
def test_the_tool_schema_matches_the_model(name: str) -> None:
    model: type[BaseModel] = TOOL_MODELS[name]
    schema = model.model_json_schema(mode="validation")
    _compare(TOOLS[name]["input_schema"], schema, schema.get("$defs", {}), name)


def test_the_skill_ships_the_same_money_code_the_app_checks_with() -> None:
    skill = (ROOT / "agent/skills/money/money.py").read_text(encoding="utf-8")
    app = (ROOT / "src/tally/money.py").read_text(encoding="utf-8")
    assert skill == app
