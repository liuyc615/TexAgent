COMMON = {"ticket:read", "knowledge:read"}
WORKSPACE = COMMON | {"conversation:read", "analytics:read", "trace:read", "knowledge:internal"}
COLLABORATOR = COMMON | {"ticket:process"}
PERMISSIONS = {
    "agent": WORKSPACE | {
        "conversation:takeover", "message:send", "ticket:create", "ticket:assign",
        "ticket:process", "message:ingest", "run:execute", "inventory:read",
    },
    "manager": WORKSPACE | {"config:write", "cost:read", "audit:read", "config:read", "knowledge:publish"},
    "quality": COLLABORATOR,
    "sales": COLLABORATOR,
    "planner": COLLABORATOR,
}


def permissions(role: str, system_access: bool) -> set[str]:
    granted = PERMISSIONS.get(role, set()).copy()
    if role == "manager" and system_access:
        granted.update({"user:manage", "batch:create"})
    return granted
