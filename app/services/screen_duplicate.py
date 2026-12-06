"""Clone the editable content of a screen with new local identifiers."""

from uuid import uuid4

from pydantic import JsonValue

from app.schemas.screen_list import ScreenListDuplicate
from app.schemas.specification import ScreenSpecification

LOCAL_POINTERS = {
    "id",
    "target_id",
    "parent_id",
    "field_id",
    "event_id",
    "transition_id",
    "state_id",
    "on_success",
    "on_failure",
}


def clone_screen_content(
    original: ScreenSpecification,
    source_id: int,
    options: ScreenListDuplicate,
    api_ids: set[int],
) -> ScreenSpecification:
    content = original.model_dump(mode="json")
    content["route"] = options.route
    content["transitions"] = [
        item
        for item in content["transitions"]
        if options.include_transitions and item["target_id"] != source_id
    ]
    retained_transitions = {item["id"] for item in content["transitions"]}
    for field in content["fields"]:
        if field.get("options_api_id") not in api_ids:
            field.pop("options_api_id", None)
    for event in content["actions"]:
        for step in event["steps"]:
            if (
                step["kind"] == "transition"
                and step.get("transition_id") not in retained_transitions
            ):
                step.pop("transition_id", None)
                step["specification_id"] = None
            if step["kind"] == "api" and step.get("specification_id") not in api_ids:
                step["specification_id"] = None
                step.pop("api_use", None)
    content["mappings"] = [
        item for item in content["mappings"] if item["target_id"] in api_ids
    ]

    mapping: dict[str, str] = {}

    def collect(value: JsonValue) -> None:
        if isinstance(value, dict):
            identifier = value.get("id")
            if isinstance(identifier, str):
                mapping[identifier] = str(uuid4())
            for child in value.values():
                collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    def remap(value: JsonValue) -> None:
        if isinstance(value, list):
            for child in value:
                remap(child)
        elif isinstance(value, dict):
            for key, child in value.items():
                if key in LOCAL_POINTERS and isinstance(child, str):
                    value[key] = mapping.get(child, child)
                elif key == "field_ids" and isinstance(child, list):
                    value[key] = [
                        mapping.get(item, item)
                        for item in child
                        if isinstance(item, str)
                    ]
                elif key == "layer_ids" and isinstance(child, dict):
                    value[key] = {
                        layer: mapping.get(local, local)
                        for layer, local in child.items()
                        if isinstance(local, str)
                    }
                elif key == "source_path" and isinstance(child, str):
                    value[key] = "/".join(
                        mapping.get(token, token) for token in child.split("/")
                    )
                else:
                    remap(child)

    collect(content)
    remap(content)
    return ScreenSpecification.model_validate(content)
