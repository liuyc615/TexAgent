"""Read-only checks through the local HTTPS proxy. Run in the API container."""
import os
import re

import httpx

origin = "https://localhost:" + os.environ.get("HTTPS_PORT", "8443")
with httpx.Client(base_url="https://web", verify=False, trust_env=False,
                  headers={"Host": origin.split("//")[1], "Origin": origin, "X-TexAgent": "1"}) as client:
    html = client.get("/").raise_for_status().text
    script = re.search(r'src="(/assets/[^"]+\.js)"', html)
    assert script and "javascript" in client.get(script[1]).raise_for_status().headers["content-type"]
    assert client.get("/api/v1/health/ready").raise_for_status().json()["status"] == "ready"
    options = client.get("/api/v1/auth/options").raise_for_status().json()
    assert options["demo_enabled"] is False
    recruiter = os.environ.get("RECRUITER_DEMO_ENABLED", "false").lower() == "true"
    assert options["recruiter_demo"] == recruiter
    if recruiter:
        result = client.post("/api/v1/auth/demo", json={"role": "agent"}, headers={"X-TexAgent": ""})
        assert result.status_code == 403 and result.json()["error"]["code"] == "CSRF_REJECTED"
    else:
        result = client.post("/api/v1/auth/demo", json={"role": "agent"})
        assert result.status_code == 403 and result.json()["error"]["code"] == "DEMO_DISABLED"
    print("OK: Vue assets, proxy, database, same-origin POST, recruiter demo:", recruiter)
