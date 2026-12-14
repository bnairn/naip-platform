"""scripts/uptime.py: the VM's uptime probe (#14). Fakes only; nothing touches the network."""

import base64
import http.client
import io
import json
import re
import socket
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import scripts.uptime as up

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "uptime.yml"
UNITS = ROOT / "deploy" / "vm"


def workflow_checks() -> list[tuple[str, str, str, str, int]]:
    text = WORKFLOW.read_text(encoding="utf-8")
    block = re.search(r"checks='(.*?)'", text, re.DOTALL)
    assert block, "uptime.yml has no checks='...' block"
    rows = []
    for line in block.group(1).splitlines():
        workload, target, method, url, expect = (part.strip() for part in line.split("|"))
        rows.append((workload, target, method, url, int(expect)))
    return rows


def workflow_attribute_keys() -> list[str]:
    text = WORKFLOW.read_text(encoding="utf-8")
    args = re.search(r"""attrs=\$\(printf '[^']*' (.*?)\| sed""", text, re.DOTALL)
    assert args, "uptime.yml's attrs printf not found"
    tokens = args.group(1).replace("\\\n", " ").split()
    return tokens[0::2]


def test_checks_match_the_workflow() -> None:
    assert [(c.workload, c.target, c.method, c.url, c.expect) for c in up.CHECKS] == workflow_checks()


def test_event_attributes_match_the_workflow() -> None:
    rec = up.record({"workload": "ari", "target": "t", "status": "ok", "status_code": "200", "duration_s": "0.1"},
                    "vm", 1)
    assert [a["key"] for a in rec["attributes"]] == workflow_attribute_keys()


def answer(code: int):
    def fetch(req: urllib.request.Request, timeout: float) -> int:
        return code
    return fetch


def raises(exc: BaseException):
    def fetch(req: urllib.request.Request, timeout: float) -> int:
        raise exc
    return fetch


def ticking(*times: float):
    it = iter(times)
    return lambda: next(it)


CHECK = up.Check("workgraph", "workgraph-mcp service", "POST", "https://example.invalid/mcp", 401)


@pytest.mark.parametrize(
    ("fetch", "code", "status"),
    [
        (answer(401), "401", "ok"),
        (answer(200), "200", "error"),
        (answer(503), "503", "error"),
        (raises(urllib.error.URLError(ConnectionRefusedError(111, "refused"))), "000", "error"),
        (raises(socket.gaierror(-2, "Name or service not known")), "000", "error"),
        (raises(http.client.RemoteDisconnected("closed")), "000", "error"),
        (raises(http.client.BadStatusLine("garbage")), "000", "error"),
        (raises(TimeoutError()), "000", "error"),
        (raises(ConnectionResetError()), "000", "error"),
    ],
)
def test_probe_records_one_status_code_and_a_numeric_duration(fetch, code: str, status: str) -> None:
    result = up.probe(CHECK, fetch, clock=ticking(10.0, 10.25))
    assert result == {"workload": "workgraph", "target": "workgraph-mcp service", "status_code": code,
                      "status": status, "duration_s": "0.250000"}


def test_probe_duration_is_capped_at_the_timeout() -> None:
    result = up.probe(CHECK, raises(TimeoutError()), clock=ticking(0.0, 25.0))
    assert result["duration_s"] == f"{up.TIMEOUT_S:.6f}"


def test_probe_sends_the_check_method_without_a_body() -> None:
    seen = {}

    def fetch(req: urllib.request.Request, timeout: float) -> int:
        seen.update(method=req.get_method(), url=req.full_url, data=req.data, timeout=timeout)
        return 401

    up.probe(CHECK, fetch)
    assert seen == {"method": "POST", "url": CHECK.url, "data": b"", "timeout": up.TIMEOUT_S}
    up.probe(up.CHECKS[0], fetch)
    assert seen["method"] == "GET" and seen["data"] is None


def test_http_status_returns_error_codes_and_does_not_follow_redirects(monkeypatch) -> None:
    class Resp(io.BytesIO):
        status = 200

    calls = []

    def fake_open(req, timeout):
        calls.append(req.full_url)
        if req.full_url.endswith("/err"):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO())
        return Resp(b"")

    monkeypatch.setattr(up._OPENER, "open", fake_open)
    assert up._http_status(urllib.request.Request("https://example.invalid/ok"), 1.0) == 200
    assert up._http_status(urllib.request.Request("https://example.invalid/err"), 1.0) == 401
    handler = up._NoRedirect()
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere.invalid/") is None


def test_payload_shape_and_push_auth() -> None:
    rec = up.record({"workload": "ari", "target": "ari.nairn.us", "status": "ok", "status_code": "200",
                     "duration_s": "0.100000"}, "vm", 123)
    body = up.payload([rec])
    logs = body["resourceLogs"][0]
    assert {a["key"]: a["value"]["stringValue"] for a in logs["resource"]["attributes"]} == {
        "service.name": "uptime-check", "service.namespace": "naip", "deployment.environment": "production"}
    record = logs["scopeLogs"][0]["logRecords"][0]
    assert record["timeUnixNano"] == "123" and record["body"] == {"stringValue": "uptime"}
    attrs = {a["key"]: a["value"]["stringValue"] for a in record["attributes"]}
    assert attrs["event"] == "uptime" and attrs["source"] == "vm" and attrs["component"] == "uptime-check"

    seen = {}

    def fetch(req: urllib.request.Request, timeout: float) -> int:
        seen.update(url=req.full_url, auth=req.get_header("Authorization"), body=json.loads(req.data))
        return 204

    assert up.push(body, "fake-key", fetch) == 204
    assert seen["url"] == up.ENDPOINT
    assert base64.b64decode(seen["auth"].removeprefix("Basic ")).decode() == f"{up.INSTANCE_ID}:fake-key"
    assert seen["body"] == body
    assert up.push(body, "fake-key", raises(urllib.error.URLError("down"))) == 0


def test_main_without_a_token_sends_nothing(monkeypatch, capsys) -> None:
    monkeypatch.delenv("NAIP_EVENTS_TOKEN", raising=False)
    assert up.main([], fetch=raises(AssertionError("no request expected"))) == 2
    assert "NAIP_EVENTS_TOKEN" in capsys.readouterr().err


def test_main_dry_run_probes_and_does_not_push(monkeypatch, capsys) -> None:
    monkeypatch.delenv("NAIP_EVENTS_TOKEN", raising=False)
    urls = []

    def fetch(req: urllib.request.Request, timeout: float) -> int:
        urls.append(req.full_url)
        return 200

    assert up.main(["--dry-run"], fetch=fetch) == 0
    assert urls == [c.url for c in up.CHECKS]
    out = capsys.readouterr().out
    assert "ari.nairn.us: 200 in" in out and "Grafana push" not in out


@pytest.mark.parametrize(("push_code", "rc"), [(204, 0), (200, 0), (401, 1), (0, 1)])
def test_main_pushes_every_check_and_fails_on_a_bad_push(monkeypatch, capsys, push_code: int, rc: int) -> None:
    monkeypatch.setenv("NAIP_EVENTS_TOKEN", "fake-key")
    pushed = []

    def fetch(req: urllib.request.Request, timeout: float) -> int:
        if req.full_url == up.ENDPOINT:
            pushed.append(json.loads(req.data))
            if push_code == 0:
                raise urllib.error.URLError("down")
            return push_code
        return 200

    assert up.main([], fetch=fetch) == rc
    records = pushed[0]["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
    assert len(records) == len(up.CHECKS)
    out = capsys.readouterr().out
    assert f"Grafana push: {push_code:03d}" in out
    assert "fake-key" not in out


def test_systemd_units_run_the_installed_script_every_five_minutes() -> None:
    service = (UNITS / "naip-uptime.service").read_text(encoding="utf-8")
    timer = (UNITS / "naip-uptime.timer").read_text(encoding="utf-8")
    assert "Type=oneshot" in service and "User=agent" in service
    exec_start = re.search(r"^ExecStart=(.*)$", service, re.MULTILINE).group(1)
    assert "/usr/local/lib/naip/uptime.py --source vm" in exec_start
    assert "--env-file=/etc/naip/uptime.env.op" in exec_start
    assert "OnUnitActiveSec=5min" in timer and "WantedBy=timers.target" in timer
    readme = (UNITS / "README.md").read_text(encoding="utf-8")
    assert "/usr/local/lib/naip/uptime.py" in readme and "/etc/naip/uptime.env.op" in readme
