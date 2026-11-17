CONTEXT_OBJECTS = ("interest_snapshot", "basket", "page_context", "questions", "candidate", "formal")


def item_references(value):
    identities = set()
    if isinstance(value, list):
        for entry in value:
            identities.update(item_references(entry))
    elif isinstance(value, dict):
        for key, entry in value.items():
            if key in ("item_id", "for_item_id") and isinstance(entry, str):
                identities.add(entry)
            elif key == "satisfies_items" and isinstance(entry, list):
                identities.update(item for item in entry if isinstance(item, str))
            elif key == "session_preferences" and isinstance(entry, dict):
                preferences = entry.get("value", entry)
                if isinstance(preferences, dict):
                    identities.update(preferences)
            identities.update(item_references(entry))
    return identities


def grounded_items(context, tool_calls):
    identities = item_references([context.get(key) for key in CONTEXT_OBJECTS])
    for call in tool_calls:
        if call["status"] in ("ok", "partial", "empty"):
            identities.update(item_references(call["result"].get("data")))
    return identities
