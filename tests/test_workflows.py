"""GitHub Actions files must parse, and every inputs.* name must exist on every trigger.

GitHub validates a workflow against the event that started the run, before any job
starts. A plain scalar that contains ': ' is a YAML syntax error (the release run
that should have tagged naip-alerts failed on that in zero seconds). `inputs.name`
is checked against that event's declared inputs: `push` has none, and a reusable
workflow's `workflow_call` inputs are a different set from `workflow_dispatch`.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import scripts.release as rel

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = WORKFLOWS / "release.yml"
PROPAGATE = WORKFLOWS / "propagate-pins.yml"
UPTIME = WORKFLOWS / "uptime.yml"
SECRETS = WORKFLOWS / "secrets.yml"

_LEVEL = {"none": 0, "read": 1, "write": 2}
_KEY = re.compile(r"([A-Za-z0-9_-]+):(.*)$")
_BLOCK = re.compile(r"[|>][+-]?\d*")
_INPUT_REF = re.compile(r"(?<![\w.])inputs\.([A-Za-z_][A-Za-z0-9_-]*)")


class Node:
    def __init__(self, value: str = "") -> None:
        self.value = value
        self.children: dict[str, Node] = {}


def _strip_comment(value: str) -> str:
    if value.startswith(("'", '"', "{", "[")):
        return value
    if " #" in value:
        return value.split(" #", 1)[0].strip()
    return value.strip()


def parse_workflow(text: str) -> dict[str, Node]:
    """Indentation map of a workflow file. List items and block scalars are skipped."""
    root: dict[str, Node] = {}
    stack: list[tuple[int, dict[str, Node]]] = [(-1, root)]
    block_floor: int | None = None
    for raw in text.splitlines():
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if block_floor is not None and indent > block_floor:
            continue
        block_floor = None
        body = raw.lstrip(" ")
        if body.startswith(("#", "-")):
            continue
        match = _KEY.match(body)
        if match is None:
            continue
        key, value = match.group(1), _strip_comment(match.group(2).strip())
        while stack[-1][0] >= indent:
            stack.pop()
        node = Node(value)
        stack[-1][1][key] = node
        stack.append((indent, node.children))
        if _BLOCK.fullmatch(value):
            block_floor = indent
    return root


def plain_scalar_colon_lines(text: str) -> list[int]:
    """Lines whose unquoted mapping value contains ': ' (rejected by GitHub's YAML parser)."""
    found: list[int] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        body = raw.strip()
        if not body or body.startswith(("#", "-")):
            continue
        match = _KEY.match(body)
        if match is None:
            continue
        value = _strip_comment(match.group(2).strip())
        if not value or value[0] in {"'", '"', "{", "[", "|", ">"} or _BLOCK.fullmatch(value):
            continue
        if ": " in value:
            found.append(number)
    return found


def input_refs(text: str) -> set[str]:
    """`inputs.name` references. `github.event.inputs.name` is not the inputs context."""
    return set(_INPUT_REF.findall(text))


def trigger_inputs(tree: dict[str, Node]) -> dict[str, set[str]]:
    declared: dict[str, set[str]] = {}
    for name, node in tree["on"].children.items():
        inputs = node.children.get("inputs")
        declared[name] = set(inputs.children) if inputs is not None else set()
    return declared


def undeclared_inputs(text: str) -> list[str]:
    refs = input_refs(text)
    problems: list[str] = []
    for trigger, names in trigger_inputs(parse_workflow(text)).items():
        missing = sorted(refs - names)
        if missing:
            problems.append(f"{trigger} does not declare {', '.join(missing)}")
    return problems


def permission_map(node: Node | None) -> dict[str, str] | None:
    if node is None:
        return None
    if node.value and not node.children:
        raise AssertionError(f"expected a permissions mapping, got {node.value!r}")
    return {key: child.value for key, child in node.children.items()}


def broader_permissions(child: dict[str, str], parent: dict[str, str]) -> list[str]:
    problems: list[str] = []
    for scope, level in child.items():
        allowed = parent.get(scope, "none")
        if _LEVEL[level] > _LEVEL[allowed]:
            problems.append(f"{scope}: {level} exceeds {allowed}")
    return problems


def test_colon_space_in_a_plain_scalar_is_the_release_parse_failure() -> None:
    bad = """        run: python3 -c 'import os; print("dry run: not tagging", os.environ["RELEASES_JSON"])'\n"""
    assert plain_scalar_colon_lines(bad) == [1]
    good = """        run: |\n          python3 -c 'import os; print("dry run: not tagging", os.environ["RELEASES_JSON"])'\n"""
    assert plain_scalar_colon_lines(good) == []


def test_release_and_propagate_workflows_are_valid_yaml_for_github() -> None:
    for path in (RELEASE, PROPAGATE):
        text = path.read_text(encoding="utf-8")
        assert plain_scalar_colon_lines(text) == [], path.name
        tree = parse_workflow(text)
        assert "jobs" in tree
        assert "on" in tree


def test_every_inputs_reference_is_declared_on_every_trigger() -> None:
    release = RELEASE.read_text(encoding="utf-8")
    propagate = PROPAGATE.read_text(encoding="utf-8")

    # push has no inputs context. workflow_dispatch booleans are read from github.event.inputs.
    assert input_refs(release) == set()
    assert undeclared_inputs(release) == []
    assert "github.event.inputs.dry_run == 'true'" in release
    assert "github.event.inputs.dry_run != 'true'" in release
    # The dry-run step, the tag step, propagate and publish.
    assert release.count("github.event.inputs.dry_run") == 4

    triggers = trigger_inputs(parse_workflow(propagate))
    assert set(triggers) == {"workflow_call", "workflow_dispatch"}
    assert triggers["workflow_call"] == triggers["workflow_dispatch"]
    assert triggers["workflow_call"] == {"releases", "package", "tag", "repos", "dry_run"}
    assert input_refs(propagate) <= triggers["workflow_call"]
    assert undeclared_inputs(propagate) == []

    call = parse_workflow(propagate)["on"].children["workflow_call"].children["inputs"].children
    dispatch = parse_workflow(propagate)["on"].children["workflow_dispatch"].children["inputs"].children
    for name in triggers["workflow_call"]:
        assert call[name].children["type"].value == dispatch[name].children["type"].value
        assert call[name].children["default"].value == dispatch[name].children["default"].value
        assert call[name].children["required"].value == "false"
        assert dispatch[name].children["required"].value == "false"


def test_an_input_missing_from_one_trigger_is_rejected() -> None:
    text = """
on:
  workflow_call:
    inputs:
      releases:
        type: string
        default: ""
  workflow_dispatch:
    inputs:
      package:
        type: string
        default: ""
jobs:
  propagate:
    steps:
      - name: Propagate pins
        env:
          RELEASES_JSON: ${{ inputs.releases }}
          PACKAGE: ${{ inputs.package }}
"""
    problems = undeclared_inputs(text)
    assert any("workflow_call" in item and "package" in item for item in problems)
    assert any("workflow_dispatch" in item and "releases" in item for item in problems)


def test_push_cannot_reference_workflow_dispatch_inputs() -> None:
    text = """
on:
  push:
    branches: [main]
  workflow_dispatch:
    inputs:
      dry_run:
        type: boolean
        default: false
jobs:
  release:
    if: inputs.dry_run == false
"""
    assert undeclared_inputs(text) == ["push does not declare dry_run"]


def test_release_permissions_and_propagate_call_pass_static_checks() -> None:
    release = parse_workflow(RELEASE.read_text(encoding="utf-8"))
    propagate = parse_workflow(PROPAGATE.read_text(encoding="utf-8"))
    workflow_perms = permission_map(release["permissions"])
    assert workflow_perms == {"contents": "write", "id-token": "write"}

    jobs = release["jobs"].children
    assert permission_map(jobs["test"].children["permissions"]) == {"contents": "read"}
    assert permission_map(jobs["release"].children["permissions"]) == {"contents": "write"}
    # Only the PyPI publish job gets an OIDC token, and it can't write to the repo (NP-0017).
    assert permission_map(jobs["publish"].children["permissions"]) == {"contents": "read", "id-token": "write"}
    for name in ("test", "release"):
        assert "id-token" not in permission_map(jobs[name].children["permissions"]), name
    for name, job in jobs.items():
        job_perms = permission_map(job.children.get("permissions"))
        effective = workflow_perms if job_perms is None else job_perms
        assert broader_permissions(effective, workflow_perms) == [], name

    propagate_job = jobs["propagate"]
    assert propagate_job.children["uses"].value == "./.github/workflows/propagate-pins.yml"
    assert input_refs(propagate_job.children["if"].value) == set()
    assert "github.event.inputs.dry_run != 'true'" in propagate_job.children["if"].value
    # Apps that require naip packages from PyPI can only lock a version once publish has uploaded it,
    # and a failed upload must not stop the URL-pinned apps' PRs (naip-platform#50).
    assert propagate_job.children["needs"].value == "[release, publish]"
    propagate_if = propagate_job.children["if"].value
    assert propagate_if.startswith("\"!cancelled() && needs.release.result == 'success'")

    caller_perms = permission_map(propagate_job.children["permissions"])
    assert caller_perms == {"contents": "read"}
    callee_perms = permission_map(propagate["permissions"])
    assert callee_perms == {"contents": "read"}
    assert broader_permissions(callee_perms, caller_perms) == []

    call = propagate["on"].children["workflow_call"]
    with_keys = set(propagate_job.children["with"].children)
    secret_keys = set(propagate_job.children["secrets"].children)
    assert with_keys <= set(call.children["inputs"].children)
    assert secret_keys == {"NAIP_APP_ID", "NAIP_APP_PRIVATE_KEY"}
    assert secret_keys <= set(call.children["secrets"].children)
    for name in secret_keys:
        assert call.children["secrets"].children[name].children["required"].value == "false"
    passed = propagate_job.children["secrets"].children
    assert passed["NAIP_APP_ID"].value == "${{ secrets.NAIP_APP_ID }}"
    assert passed["NAIP_APP_PRIVATE_KEY"].value == "${{ secrets.NAIP_APP_PRIVATE_KEY }}"

    text = RELEASE.read_text(encoding="utf-8")
    propagate_text = PROPAGATE.read_text(encoding="utf-8")
    assert "NAIP_RELEASE_PAT" not in text
    assert "NAIP_RELEASE_PAT" not in propagate_text
    assert 'packages/naip-*/pyproject.toml' in text
    dry_run = release["on"].children["workflow_dispatch"].children["inputs"].children["dry_run"]
    assert dry_run.children["type"].value == "boolean"
    assert dry_run.children["default"].value == "false"


APP_TOKEN_ACTION = "actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc"


def app_token_repositories(text: str) -> list[str]:
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "repositories: |")
    indent = len(lines[start]) - len(lines[start].lstrip(" "))
    names: list[str] = []
    for line in lines[start + 1 :]:
        if not line.strip():
            break
        if len(line) - len(line.lstrip(" ")) <= indent:
            break
        names.append(line.strip())
    return names


def gate_script() -> str:
    lines = PROPAGATE.read_text(encoding="utf-8").splitlines()
    header = next(i for i, line in enumerate(lines) if line.strip() == "set -euo pipefail")
    end = next(i for i in range(header, len(lines)) if 'echo "enabled=true"' in lines[i])
    assert lines[end + 1].strip() == "fi"
    return "\n".join(line.strip() for line in lines[header : end + 2]) + "\n"


def test_app_token_is_scoped_to_the_consumer_manifest() -> None:
    text = PROPAGATE.read_text(encoding="utf-8")
    consumers = rel.load_consumers(ROOT / "releases" / "consumers.json")
    assert app_token_repositories(text) == [item.repo for item in consumers]
    assert "owner: ${{ github.repository_owner }}" in text
    assert APP_TOKEN_ACTION in text
    assert "permission-contents: write" in text
    assert "permission-pull-requests: write" in text
    assert "permission-workflows" not in text
    assert "NAIP_APP_TOKEN: ${{ steps.app-token.outputs.token }}" in text
    for path in (RELEASE, PROPAGATE):
        uses = re.findall(r"uses:\s*(\S+)", path.read_text(encoding="utf-8"))
        assert uses
        for ref in uses:
            if ref.startswith("./"):
                continue
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref


def run_app_secret_gate(app_id: str, app_key: str, tmp_path: Path) -> tuple[str, str]:
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    env = os.environ.copy()
    env["APP_ID"] = app_id
    env["APP_KEY"] = app_key
    env["GITHUB_OUTPUT"] = str(output)
    result = subprocess.run(["bash", "-c", gate_script()], capture_output=True, text=True, env=env, check=True)
    return result.stdout, output.read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(
    ("app_id", "app_key", "enabled", "notice_names"),
    [
        ("", "", "false", "NAIP_APP_ID and NAIP_APP_PRIVATE_KEY not set"),
        ("123", "", "false", "NAIP_APP_PRIVATE_KEY not set"),
        ("", "fake-key", "false", "NAIP_APP_ID not set"),
        ("123", "fake-key", "true", ""),
    ],
)
def test_pin_gate_skips_unless_both_app_secrets_are_set(
    app_id: str, app_key: str, enabled: str, notice_names: str, tmp_path: Path
) -> None:
    stdout, output = run_app_secret_gate(app_id, app_key, tmp_path)
    assert output.strip() == f"enabled={enabled}"
    notices = [line for line in stdout.splitlines() if line.startswith("::notice")]
    if enabled == "true":
        assert notices == []
        assert stdout == ""
        return
    assert len(notices) == 1
    assert notice_names in notices[0]
    assert "Pin propagation skipped" in notices[0]
    if notice_names.startswith("NAIP_APP_ID not set"):
        assert "NAIP_APP_PRIVATE_KEY" not in notices[0]
    if notice_names.startswith("NAIP_APP_PRIVATE_KEY not set"):
        assert "NAIP_APP_ID and" not in notices[0]


def test_secret_scan_runs_on_every_push_and_pr_with_a_read_only_token() -> None:
    text = SECRETS.read_text(encoding="utf-8")
    assert plain_scalar_colon_lines(text) == []
    tree = parse_workflow(text)
    assert {"push", "pull_request", "workflow_dispatch"} <= set(tree["on"].children)
    assert tree["on"].children["push"].children == {}  # no branch filter: feature branches are scanned too
    assert permission_map(tree["permissions"]) == {"contents": "read", "pull-requests": "read"}
    job = tree["jobs"].children["gitleaks"]
    assert permission_map(job.children.get("permissions")) is None
    assert "fetch-depth: 0" in text
    uses = re.findall(r"uses:\s*(\S+)", text)
    assert any(ref.startswith("gitleaks/gitleaks-action@") for ref in uses)
    for ref in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref


def uptime_parse_snippet() -> str:
    """The lines of uptime.yml's loop from the curl call to the status line, dedented."""
    lines = UPTIME.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip().startswith("out=$(curl "))
    end = next(i for i in range(start, len(lines)) if lines[i].strip().startswith("status=ok"))
    return "\n".join(line.strip() for line in lines[start : end + 1])


def run_uptime_snippet(curl_output: str, curl_rc: int) -> tuple[str, str, str]:
    """Run the workflow's parse lines under `bash -e` (GitHub's default) with a fake curl."""
    script = (
        "set -eu\n"
        f"curl() {{ printf '%s' {curl_output!r}; return {curl_rc}; }}\n"
        "method=GET; url=http://127.0.0.1:9; expect=200\n"
        f"{uptime_parse_snippet()}\n"
        'printf "%s|%s|%s" "$code" "$secs" "$status"\n'
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    code, secs, status = result.stdout.split("|")
    return code, secs, status


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(
    ("curl_output", "curl_rc", "expected"),
    [
        ("200 0.123456", 0, ("200", "0.123456", "ok")),
        ("503 0.5", 0, ("503", "0.5", "error")),
        # Run 49165148300: a 20 s timeout (curl exit 28) used to record code "000 20.002825000".
        ("000 20.002825", 28, ("000", "20.002825", "error")),
        ("000 0.000210", 7, ("000", "0.000210", "error")),
        ("", 6, ("000", "20", "error")),
    ],
)
def test_uptime_check_records_one_status_code_and_a_numeric_duration(
    curl_output: str, curl_rc: int, expected: tuple[str, str, str]
) -> None:
    code, secs, status = run_uptime_snippet(curl_output, curl_rc)
    assert (code, secs, status) == expected
    assert re.fullmatch(r"\d{3}", code)
    float(secs)
