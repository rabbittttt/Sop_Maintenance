"""Confirm a target month through the same grid save as the planning page."""
import uuid


def confirm_month(store, month):
    state = store.state()
    view = store.generation_view()
    return store.save_grid_batch({
        "request_id": str(uuid.uuid4()), "owner": "Test", "generation_mode": view["mode"],
        "generation_rule_signature": view["rule_signature"], "changes": [], "entries": [], "catalog_changes": [],
        "committee": {"period": state["current_month"], "level": 1, "scope": "all",
                      "start_month": month, "end_month": month, "base_revision": state["committee"]["base_revision"]},
    })["committee"]["id"]
