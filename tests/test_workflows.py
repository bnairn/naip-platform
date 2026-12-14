"""GitHub Actions files must parse, and every inputs.* name must exist on every trigger.

GitHub validates a workflow against the event that started the run, before any job
starts. A plain scalar that contains ': ' is a YAML syntax error (the release run
that should have tagged naip-alerts failed on that in zero seconds). `inputs.name`
is checked against that event's declared inputs: `push` has none, and a reusable
workflow's `workflow_call` inputs are a different set from `workflow_dispatch`.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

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
    assert release.count("github.event.inputs.dry_run") == 3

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
    assert workflow_perms == {"contents": "write"}

    jobs = release["jobs"].children
    assert permission_map(jobs["test"].children["permissions"]) == {"contents": "read"}
    assert permission_map(jobs["release"].children["permissions"]) == {"contents": "write"}
    for name, job in jobs.items():
        job_perms = permission_map(job.children.get("permissions"))
        effective = workflow_perms if job_perms is None else job_perms
        assert broader_permissions(effective, workflow_perms) == [], name

    propagate_job = jobs["propagate"]
    assert propagate_job.children["uses"].value == "./.github/workflows/propagate-pins.yml"
    assert input_refs(propagate_job.children["if"].value) == set()
    assert "github.event.inputs.dry_run != 'true'" in propagate_job.children["if"].value

    caller_perms = permission_map(propagate_job.children["permissions"])
    assert caller_perms == {"contents": "read"}
    callee_perms = permission_map(propagate["permissions"])
    assert callee_perms == {"contents": "read"}
    assert broader_permissions(callee_perms, caller_perms) == []

    call = propagate["on"].children["workflow_call"]
    with_keys = set(propagate_job.children["with"].children)
    secret_keys = set(propagate_job.children["secrets"].children)
    assert with_keys <= set(call.children["inputs"].children)
    assert secret_keys == {"NAIP_RELEASE_PAT"}
    assert secret_keys <= set(call.children["secrets"].children)
    assert call.children["secrets"].children["NAIP_RELEASE_PAT"].children["required"].value == "false"

    text = RELEASE.read_text(encoding="utf-8")
    assert 'packages/naip-*/pyproject.toml' in text
    dry_run = release["on"].children["workflow_dispatch"].children["inputs"].children["dry_run"]
    assert dry_run.children["type"].value == "boolean"
    assert dry_run.children["default"].value == "false"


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
