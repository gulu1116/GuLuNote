"""Only for the dedicated local Compose acceptance stack. Never approves sign-in."""
import http.cookiejar
import json
from pathlib import Path
import time
import urllib.request
from uuid import uuid4

origin = "http://127.0.0.1:18011"
http = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
)
csrf = ""
epoch = ""


def call(path, **fields):
    body = None
    if fields:
        body = json.dumps({"operation_id": str(uuid4()), "library_epoch": epoch, **fields}).encode()
    req = urllib.request.Request(origin + "/api/v1" + path, data=body,
        headers={"Origin": origin, "X-CSRF-Token": csrf, "Content-Type": "application/json"})
    with http.open(req, timeout=60) as response:
        return json.load(response)["data"]


boot = call("/bootstrap")
csrf, epoch = boot["csrf_token"], boot["library_epoch"]
p = call("/providers", display_name="Official device start/cancel acceptance", kind="codex")
prefix = "/providers/" + p["id"]
status = call(prefix + "/codex/status")
assert not status["authenticated"] and status["version"] == "0.163.0"
try:
    login = call(prefix + "/codex/login", expected_revision=p["revision"])
    assert login["state"] == "pending" and login["userCode"]
    assert login["verificationUrl"] == "https://auth.openai.com/codex/device"
    cancel = call(prefix + "/codex/cancel-login", expected_revision=login["revision"])
    assert cancel["cancelled"]
    status = call(prefix + "/codex/status")
    assert not status["authenticated"] and status["login"]["state"] == "cancelled"
    logout = call(prefix + "/codex/logout", expected_revision=cancel["revision"])
    assert not logout["authenticated"]
finally:
    current = next(x for x in call("/providers")["items"] if x["id"] == p["id"])
    call(prefix + "/delete", expected_revision=current["revision"])
for _ in range(100):
    cleanups = [x for x in call("/jobs")["items"] if x["type"] == "codex_auth_cleanup"]
    if cleanups and all(x["state"] == "succeeded" for x in cleanups):
        break
    time.sleep(0.2)
else:
    raise AssertionError("Authorization cleanup did not complete")
result = {
    "real_official_binary": "codex-cli 0.163.0",
    "real_application_to_sidecar_status": "passed",
    "real_official_device_login_start": "passed",
    "real_official_device_login_cancel": "passed",
    "logout_and_deleted_provider_cleanup": "passed",
    "account_authorization": "not_completed",
    "model_call": "not_performed",
    "credentials_or_device_codes_in_evidence": False,
}
destination = Path(__file__).parents[1] / "official-device.json"
destination.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
print(json.dumps(result, ensure_ascii=False, indent=2))
