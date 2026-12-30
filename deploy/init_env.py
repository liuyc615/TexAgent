"""Create a local Compose environment once, without logging secrets."""
import os
import secrets
from pathlib import Path

root = Path(__file__).resolve().parent
target = root / ".env"
template = (root / ".env.example").read_text(encoding="utf-8")
values = {
    "POSTGRES_PASSWORD": secrets.token_hex(32),
    "MODEL_ENCRYPTION_KEY": secrets.token_urlsafe(32) + "=",
}
try:
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
except FileExistsError:
    print("Keeping existing .env")
else:
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        for line in template.splitlines():
            key, _, default = line.partition("=")
            print(f"{key}={values.get(key, default)}", file=output)
    print("Created .env")
