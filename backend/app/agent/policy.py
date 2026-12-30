def batch_clock(batch):
    return getattr(batch, "clock_now", batch.initial_time)


def batch_policy(batch):
    return getattr(
        batch,
        "policy",
        {
            "auto_paused": False,
            "suggest_only": False,
            "auto_intents": ["stock", "spec", "greeting", "order"],
            "receipt_mode": "success", "query_rewrite_enabled": True,
        },
    )


def policy_block(route: str, intent: str, policy: dict, initial_version: int | None) -> str | None:
    if route not in {"auto", "clarify"}:
        return None
    if policy.get("auto_paused"):
        return "AUTO_PAUSED"
    if initial_version != policy.get("version"):
        return "POLICY_CHANGED"
    if policy.get("suggest_only"):
        return "SUGGEST_ONLY"
    if intent not in policy.get("auto_intents", []):
        return "INTENT_NOT_ENABLED"
    return None
