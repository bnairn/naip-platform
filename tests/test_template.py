"""Render the template and run the generated app's tests, offline.

A full `copier copy` needs the network (copier runs `uv lock`, which fetches the naip packages from PyPI), so
this renders the Jinja itself with the answers copier would use, names included (a file whose name renders
empty is left out, as copier does). The generated tests then run against this workspace's packages, which are
the versions `copier.yml` pins (test_copier_pins_are_released_versions).
"""

from __future__ import annotations

import importlib
import importlib.util
import itertools
import json
import os
import re
import subprocess
import sys
import tomllib
import types
from pathlib import Path

import jinja2
import pytest

import scripts.release as rel

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "template"
PIN_RE = re.compile(r'^(naip_[a-z_]+): \{type: str, default: "([^"]+)"', re.MULTILINE)
PINS = dict(PIN_RE.findall((ROOT / "copier.yml").read_text(encoding="utf-8")))
BASE = ["naip-alerts", "naip-config", "naip-cost", "naip-evals", "naip-llm", "naip-obs"]
EXTRAS = {"embeddings": "naip-embeddings", "kg_schema": "naip-kg-schema", "agent": "naip-agent-kit"}


def _answers(kind: str, package: str, **extras: bool) -> dict:
    return {"app_name": "Test App", "app_slug": "test-app", "package": package, "description": "An AI app",
            "kind": kind, "llm_model": "claude-opus-5-5", "deploy": "cloudrun", "gcp_project": "test-project",
            "region": "us-west1", "github_repo": "bnairn/test-app", "op_vault": "VAULT", "evals": True, "alerts": True,
            **dict.fromkeys(EXTRAS, False), **extras, **PINS}


def _render(path: Path, answers: dict) -> str:
    return jinja2.Template(path.read_text(encoding="utf-8"), keep_trailing_newline=True).render(**answers)


def _naip_requirements(rendered: dict) -> dict[str, str]:
    reqs = rendered["project"]["dependencies"] + rendered["dependency-groups"]["dev"]
    found = {}
    for req in reqs:
        if match := re.fullmatch(r"(naip-[a-z0-9-]+)(\[[a-z]+\])?([<>=].*)", req):
            found[match.group(1)] = match.group(3)
    return found


@pytest.mark.parametrize(("kind", "extras"), [("work", False), ("personal", False), ("work", True)])
def test_template_requires_the_naip_packages_from_pypi(kind, extras):
    """Each naip package is a PyPI range, the one scripts/release.py moves on release (naip-platform#50)."""
    text = _render(TEMPLATE / "pyproject.toml.jinja", _answers(kind, "test_app", **dict.fromkeys(EXTRAS, extras)))
    assert "github.com" not in text and "allow-direct-references" not in text
    rendered = tomllib.loads(text)
    found = _naip_requirements(rendered)
    assert sorted(found) == sorted(BASE + (list(EXTRAS.values()) if extras else []))
    for package, spec in found.items():
        assert spec == rel.version_range(PINS[package.replace("-", "_")]), package
    assert found["naip-obs"] == f">={PINS['naip_obs']},<0.{int(PINS['naip_obs'].split('.')[1]) + 1}"
    assert ("naip-config[settings]" + found["naip-config"]) in rendered["project"]["dependencies"]
    if extras:
        assert ("naip-embeddings[openai]" + found["naip-embeddings"]) in rendered["project"]["dependencies"]
    # NP-0004's cooldown would hide a naip release for a week; every naip package is exempt, including
    # naip-neo4j, which naip-kg-schema brings in.
    uv = rendered["tool"]["uv"]
    assert uv["exclude-newer"] == "7 days"
    assert uv["exclude-newer-package"] == dict.fromkeys(list(found) + (["naip-neo4j"] if extras else []), False)


def test_copier_pins_are_released_versions():
    """The template's defaults are the workspace's current versions, so a new app starts on the latest release."""
    versions = {p.name: p.version for p in rel.discover_packages(ROOT)}
    assert sorted(PINS) == sorted(name.replace("-", "_") for name in BASE + list(EXTRAS.values()))
    assert {k.replace("_", "-"): v for k, v in PINS.items()} == {
        name: versions[name] for name in BASE + list(EXTRAS.values())
    }


def test_version_range_macro_handles_1x():
    text = _render(TEMPLATE / "pyproject.toml.jinja", {**_answers("work", "test_app"), "naip_obs": "1.2.0"})
    assert _naip_requirements(tomllib.loads(text))["naip-obs"] == rel.version_range("1.2.0") == ">=1.2.0,<2"


@pytest.mark.parametrize("kind", ["work", "personal"])
def test_rendered_python_compiles(kind):
    answers = _answers(kind, "test_app", **dict.fromkeys(EXTRAS, True))
    files = sorted((TEMPLATE / "src").rglob("*.py*.jinja")) + sorted((TEMPLATE / "tests").glob("*.py*.jinja"))
    assert len(files) >= 11
    for path in files:
        compile(_render(path, answers), str(path), "exec")


@pytest.mark.parametrize("kind", ["work", "personal"])
def test_generated_settings_build_with_no_env_file(kind, tmp_path, monkeypatch):
    package = f"rendered_{kind}_app"
    target = tmp_path / "src" / package
    target.mkdir(parents=True)
    (target / "__init__.py").write_text("")
    source = TEMPLATE / "src" / "{{package}}" / "settings.py.jinja"
    (target / "settings.py").write_text(_render(source, _answers(kind, package)), encoding="utf-8")
    work = tmp_path / "cwd"
    work.mkdir()
    monkeypatch.chdir(work)                      # no .env in the working directory
    for name in ("APP_ENV", "LOG_LEVEL", "K_SERVICE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.syspath_prepend(str(tmp_path / "src"))
    try:
        settings = importlib.import_module(f"{package}.settings")
        s = settings.get_settings()
        assert (s.app_env, s.log_level) == ("dev", "INFO")
        assert settings.get_settings() is s
        assert settings.service_name() == "test-app"
        monkeypatch.setenv("K_SERVICE", "test-app-svc")
        assert settings.service_name() == "test-app-svc"
    finally:
        for name in [m for m in sys.modules if m == package or m.startswith(package + ".")]:
            del sys.modules[name]


def _render_app(answers: dict, dest: Path) -> list[str]:
    """Write the generated app to `dest` as copier would (without its answers file and `uv lock` task)."""
    written = []
    for src in sorted(p for p in TEMPLATE.rglob("*") if p.is_file()):
        rel_path = src.relative_to(TEMPLATE)
        if "_copier_conf" in str(rel_path):
            continue
        parts = [jinja2.Template(part).render(**answers) for part in rel_path.parts]
        templated = parts[-1].endswith(".jinja")
        if templated:
            parts[-1] = parts[-1].removesuffix(".jinja")
        if not all(parts):
            continue                             # a name that renders empty: copier leaves the file out
        out = dest.joinpath(*parts)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_render(src, answers) if templated else src.read_text(encoding="utf-8"), encoding="utf-8")
        written.append("/".join(parts))
    return written


def _run(cmd: list[str], cwd: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NAIP_", "COV_", "PYTEST_"))}
    env["PYTHONPATH"] = str(cwd / "src")
    proc = subprocess.run(cmd, check=False, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, f"{' '.join(cmd[2:])} failed:\n{proc.stdout}\n{proc.stderr}"


COMBINATIONS = [("work", *flags) for flags in itertools.product([False, True], repeat=3)] + [
    ("personal", True, True, True)]


@pytest.mark.parametrize(("kind", "embeddings", "kg_schema", "agent"), COMBINATIONS)
def test_generated_app_passes_its_own_tests_and_lint(kind, embeddings, kg_schema, agent, tmp_path):
    """Each combination of the optional packages renders an app whose ruff check and tests pass, as its CI runs them."""
    flags = {"embeddings": embeddings, "kg_schema": kg_schema, "agent": agent}
    package = f"app_{kind}_{''.join(str(int(v)) for v in flags.values())}"
    app = tmp_path / "app"
    written = _render_app(_answers(kind, package, **flags), app)
    for flag, module, test in [("embeddings", "embeddings", "test_embeddings"), ("kg_schema", "schema", "test_schema"),
                               ("agent", "agent", "test_agent")]:
        assert (f"src/{package}/{module}.py" in written) is flags[flag]
        assert (f"tests/{test}.py" in written) is flags[flag]
    assert "tests/test_app.py" in written and "tests/test_evals.py" in written
    env_example = (app / ".env.example").read_text(encoding="utf-8")
    assert ("NAIP_EMBED_PROVIDER=" in env_example) is embeddings
    assert ("NEO4J_URI=" in env_example) is kg_schema
    _run([sys.executable, "-m", "ruff", "check", "--no-cache", "."], app)
    _run([sys.executable, "-m", "coverage", "run", "--data-file=.coverage", "-m", "pytest", "-q",
          "-p", "no:cacheprovider", "tests"], app)
    _run([sys.executable, "-m", "coverage", "report", "--data-file=.coverage", "--fail-under=70"], app)


def _env_keys(text: str) -> list[str]:
    return [line.split("=", 1)[0] for line in text.splitlines() if line and not line.startswith("#")]


# naip-control's audit: an `op://` reference, or a value whose name says secret must be empty.
SECRET_NAME = re.compile(r"(?i)(secret|passw(?:or)?d|token|api_?key|private_?key|webhook)")


@pytest.mark.parametrize(("kind", "deploy", "flags"), [
    ("work", "cloudrun", False), ("work", "none", True), ("personal", "none", True), ("personal", "cloudrun", False)])
def test_generated_app_has_the_standard_files(kind, deploy, flags, tmp_path):
    """ARCHITECTURE.md, decisions/, .env.op, /health, a coverage floor and a secret scan (naip-platform#141)."""
    answers = {**_answers(kind, "test_app", **dict.fromkeys(EXTRAS, flags)), "deploy": deploy}
    written = _render_app(answers, tmp_path)
    for path in ("ARCHITECTURE.md", "decisions/0001-template.md", ".env.op", ".github/workflows/secrets.yml"):
        assert path in written, path
    arch = (tmp_path / "ARCHITECTURE.md").read_text(encoding="utf-8")
    assert ("Cloud Run in `test-project`" in arch) is (deploy == "cloudrun")
    assert "{{" not in arch and "{%" not in arch
    decision = (tmp_path / "decisions/0001-template.md").read_text(encoding="utf-8")
    assert f"| deploy | {deploy} |" in decision and "an untagged commit" in decision
    # copier doesn't trim block tags: a false `{% if %}` on its own line would leave a blank line that splits a table.
    for text in (arch, decision):
        assert "|\n\n|" not in text and "\n\n\n" not in text

    example = (tmp_path / ".env.example").read_text(encoding="utf-8")
    env_op = (tmp_path / ".env.op").read_text(encoding="utf-8")
    assert _env_keys(env_op) == _env_keys(example)
    assert "\n\n\n" not in env_op
    for line in env_op.splitlines():
        if line and not line.startswith("#") and SECRET_NAME.search(line.split("=", 1)[0]):
            value = line.split("=", 1)[1]
            assert value == "" or value == f"op://VAULT/test-app/{line.split('=', 1)[0]}", line
    assert f"{'ANTHROPIC' if kind == 'work' else 'OPENROUTER'}_API_KEY=op://VAULT/test-app/" in env_op
    assert "VAULT is a placeholder" in env_op
    assert "**Before the first `op run`:**" in (tmp_path / "README.md").read_text(encoding="utf-8")

    app_py = (tmp_path / "src/test_app/app.py").read_text(encoding="utf-8")
    assert '@api.get("/health")' in app_py and "def health(" in app_py
    ci = (tmp_path / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "coverage report --fail-under=70" in ci and "coverage run -m pytest" in ci
    assert "coverage" in "".join(tomllib.loads((tmp_path / "pyproject.toml").read_text())["dependency-groups"]["dev"])
    scan = (tmp_path / ".github/workflows/secrets.yml").read_text(encoding="utf-8")
    assert re.search(r"gitleaks/gitleaks-action@[0-9a-f]{40}\b", scan)
    assert "fetch-depth: 0" in scan and "pull-requests: read" in scan


def test_named_vault_drops_the_placeholder_notes(tmp_path):
    _render_app({**_answers("work", "test_app"), "op_vault": "Apps"}, tmp_path)
    env_op = (tmp_path / ".env.op").read_text(encoding="utf-8")
    assert "ANTHROPIC_API_KEY=op://Apps/test-app/ANTHROPIC_API_KEY" in env_op
    assert "placeholder" not in env_op
    assert "Before the first" not in (tmp_path / "README.md").read_text(encoding="utf-8")


def test_skip_if_exists_lists_files_the_template_writes():
    """`copier update` leaves these to the app; each must be a file the template renders."""
    copier_yml = (ROOT / "copier.yml").read_text(encoding="utf-8")
    block = re.search(r"^_skip_if_exists:\n((?:  - .+\n)+)", copier_yml, re.MULTILINE)
    assert block
    skipped = [line.strip()[2:] for line in block.group(1).splitlines()]
    assert skipped == ["ARCHITECTURE.md", "decisions/0001-template.md", ".env.op"]
    for path in skipped:
        assert (TEMPLATE / f"{path}.jinja").is_file(), path


# --- Cloud Run deploys: who can get the deployer's token (naip-platform#144) ---

DEPLOY_WORKFLOW = "bnairn/test-app/.github/workflows/deploy.yml@refs/heads/main"
OUR_CLAUSE = ("assertion.repository_id == '42' && assertion.repository == 'bnairn/test-app' "
              f"&& assertion.ref == 'refs/heads/main' && assertion.workflow_ref == '{DEPLOY_WORKFLOW}'")
OTHER_CLAUSE = ("assertion.repository == 'bnairn/other' && assertion.ref == 'refs/heads/main' "
                "&& assertion.workflow_ref == 'bnairn/other/.github/workflows/deploy.yml@refs/heads/main'")


def _top_level_block(text: str, key: str) -> str:
    """The lines under a top-level YAML key, up to the next top-level key."""
    match = re.search(rf"^{key}:\n((?:[ \n].*\n?)*)", text, re.MULTILINE)
    assert match, key
    return match.group(1)


def _jobs(workflow: str) -> dict[str, str]:
    """Each job's lines, keyed by job name (two-space indented keys under `jobs:`)."""
    jobs: dict[str, str] = {}
    name = None
    for line in _top_level_block(workflow, "jobs").splitlines():
        if match := re.fullmatch(r"  ([A-Za-z0-9_-]+):\s*", line):
            name = match.group(1)
            jobs[name] = ""
        elif name:
            jobs[name] += line + "\n"
    return jobs


@pytest.mark.parametrize("kind", ["work", "personal"])
def test_only_the_deploy_job_can_get_a_token(kind, tmp_path):
    """No job that runs the repo's code (uv, ruff, pytest) holds id-token: write, and the workflow doesn't grant it."""
    _render_app({**_answers(kind, "test_app"), "deploy": "cloudrun"}, tmp_path)
    workflow = (tmp_path / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
    assert "{%" not in workflow and "{{ vars.WIF_PROVIDER }}" in workflow
    assert "id-token" not in _top_level_block(workflow, "permissions")
    jobs = _jobs(workflow)
    assert set(jobs) == {"test", "deploy"}
    assert "pytest" in jobs["test"] and "id-token" not in jobs["test"]
    assert re.search(r"^    permissions:\n      contents: read\n(?!      id-token)", jobs["test"], re.MULTILINE)
    assert "needs: test" in jobs["deploy"] and "id-token: write" in jobs["deploy"]
    for name, body in jobs.items():
        if "id-token" in body:
            assert not re.search(r"\b(pytest|uv|ruff|python3?|pip)\b", body), name
    # The token is minted only after the tests pass.
    assert jobs["deploy"].index("needs: test") < jobs["deploy"].index("google-github-actions/auth@")


def test_setup_sh_condition_admits_only_the_deploy_workflow_on_main(tmp_path):
    _render_app(_answers("work", "test_app"), tmp_path)
    setup = (tmp_path / "infra/setup.sh").read_text(encoding="utf-8")
    assert "DEPLOY_WORKFLOW=\"${REPO}/.github/workflows/deploy.yml@refs/heads/main\"" in setup
    assert "assertion.workflow_ref == '${DEPLOY_WORKFLOW}'" in setup
    assert "assertion.repository_id == '${REPO_ID}'" in setup
    # Every condition setup.sh sets is CONDITION, or CONDITION merged into an existing provider's.
    assert re.findall(r'--attribute-condition "([^"]*)"', setup) == ["$merged", "$CONDITION"]
    assert (tmp_path / "infra/wif_condition.py").is_file()


def _wif_condition() -> types.ModuleType:
    """infra/wif_condition.py, loaded without writing a __pycache__ into the template (copier would copy it)."""
    path = TEMPLATE / "{% if deploy == 'cloudrun' %}infra{% endif %}" / "wif_condition.py"
    spec = importlib.util.spec_from_file_location("template_wif_condition", path)
    module = importlib.util.module_from_spec(spec)
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


def test_wif_condition_merge_keeps_other_repos_and_replaces_ours():
    wif = _wif_condition()
    repo = "bnairn/test-app"
    old_ours = "assertion.repository=='bnairn/test-app' && assertion.ref=='refs/heads/main'"
    assert wif.merge(repo, OUR_CLAUSE, "") == (OUR_CLAUSE, [])
    assert wif.merge(repo, OUR_CLAUSE, old_ours) == (OUR_CLAUSE, [])
    assert wif.merge(repo, OUR_CLAUSE, OUR_CLAUSE) == (OUR_CLAUSE, [])
    third = "assertion.repository == \"bnairn/third\" && assertion.ref == 'refs/heads/main'"
    for current in (f"({OTHER_CLAUSE}) || ({old_ours}) || ({third})", f"{old_ours} || {OTHER_CLAUSE} || {third}",
                    f"(({OTHER_CLAUSE})) || {third}"):
        merged, kept = wif.merge(repo, OUR_CLAUSE, current)
        assert kept == [OTHER_CLAUSE, third]
        assert merged == f"({OUR_CLAUSE}) || ({OTHER_CLAUSE}) || ({third})"
        # A rerun on the merged condition changes nothing.
        assert wif.merge(repo, OUR_CLAUSE, merged)[0] == merged
    # `||` inside a string literal doesn't split a clause.
    odd = "assertion.repository == 'bnairn/other' && assertion.ref == 'a || b'"
    assert wif.merge(repo, OUR_CLAUSE, odd) == (f"({OUR_CLAUSE}) || ({odd})", [odd])


@pytest.mark.parametrize("current", [
    "assertion.repository_owner == 'bnairn'",                                       # pins no repo
    "assertion.repository == 'bnairn/a' || assertion.repository == 'bnairn/b' || x",  # a bare `x` clause
    "(assertion.repository == 'bnairn/a' || assertion.repository == 'bnairn/test-app') && true",
    "assertion.repository == 'bnairn/a' && assertion.repository == 'bnairn/b'",      # two pins in one clause
    "assertion.repository == 'bnairn/a' && assertion.workflow_ref.startsWith('bnairn/test-app/')",
    "assertion.repository == 'bnairn/a' && x ? true : true",                         # `? :` binds loosest
    "(assertion.repository == 'bnairn/a'",
    "assertion.repository == 'bnairn/a' || ",
    "assertion.repository == 'bnairn/a",
])
def test_wif_condition_refuses_what_it_cant_attribute(current):
    wif = _wif_condition()
    with pytest.raises(wif.ConditionError):
        wif.merge("bnairn/test-app", OUR_CLAUSE, current)
    assert wif.main(["wif_condition.py", "bnairn/test-app", OUR_CLAUSE, current]) == 1


def test_wif_condition_matches_repo_names_whole():
    """A repo whose name starts with this one's is another repo: its clause is kept (naip-platform#151)."""
    wif = _wif_condition()
    ours = OUR_CLAUSE.replace("bnairn/test-app", "bnairn/app").replace("'42'", "'7'")
    two = ("assertion.repository == 'bnairn/app-two' && assertion.ref == 'refs/heads/main' "
           "&& assertion.workflow_ref == 'bnairn/app-two/.github/workflows/deploy.yml@refs/heads/main'")
    assert wif.merge("bnairn/app", ours, two) == (f"({ours}) || ({two})", [two])
    for other in ("bnairn/app.github", "bnairn/apps", "xbnairn/app", "bnairn/app_2"):
        clause = f"assertion.repository == '{other}' && assertion.ref == 'refs/heads/main'"
        assert wif.merge("bnairn/app", ours, clause)[1] == [clause], other
    # And the other way round: bnairn/app-two's setup keeps bnairn/app's clause.
    assert wif.merge("bnairn/app-two", two, ours)[1] == [ours]


@pytest.mark.parametrize("named", [
    "assertion.workflow_ref == 'bnairn/app/.github/workflows/deploy.yml@refs/heads/main'",
    "assertion.workflow_ref.startsWith(\"bnairn/app/\")",
    "assertion.sub.contains('repo:bnairn/app:')",
    "assertion.workflow_ref.startsWith('BNAIRN/App/')",
    "assertion.workflow_ref.startsWith('bnairn\\x2fapp/')",  # an escape could spell the name
])
def test_wif_condition_refuses_another_repos_clause_naming_this_one(named):
    wif = _wif_condition()
    clause = f"assertion.repository == 'bnairn/app-two' && {named}"
    assert wif.names_repo("bnairn/app", clause)
    with pytest.raises(wif.ConditionError, match="can't tell whose"):
        wif.merge("bnairn/app", OUR_CLAUSE, clause)


def test_wif_mapping_adds_workflow_ref_and_keeps_the_rest():
    wif = _wif_condition()
    assert wif.merge_mapping(OLD_MAPPING) == ("google.subject=assertion.sub,attribute.repository=assertion.repository,"
                                              "attribute.ref=assertion.ref,attribute.workflow_ref=assertion.workflow_ref")
    custom = json.dumps({"attributeMapping": {"google.subject": "assertion.sub",
                                              "attribute.actor": "assertion.actor"}})
    assert wif.merge_mapping(custom) == ("google.subject=assertion.sub,attribute.actor=assertion.actor,"
                                         "attribute.workflow_ref=assertion.workflow_ref")
    assert wif.merge_mapping(CURRENT_MAPPING) == ""
    assert wif.merge_mapping(json.dumps(json.loads(CURRENT_MAPPING)["attributeMapping"])) == ""  # bare map
    assert wif.main(["wif_condition.py", "--mapping", CURRENT_MAPPING]) == 0


@pytest.mark.parametrize("mapping", [
    json.dumps({"attributeMapping": {"google.subject": "assertion.sub",
                                     "attribute.workflow_ref": "assertion.job_workflow_ref"}}),  # mapped elsewhere
    json.dumps({"attributeMapping": {"google.subject": "assertion.sub",
                                     "attribute.x": "assertion.a + ',' + assertion.b"}}),       # a comma
    json.dumps({"attributeMapping": ["google.subject"]}),
    json.dumps(["google.subject"]),
    "not json",
])
def test_wif_mapping_refuses_what_it_cant_keep(mapping):
    wif = _wif_condition()
    assert wif.main(["wif_condition.py", "--mapping", mapping]) == 1


FAKE_GCLOUD = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_LOG"
case "$*" in
  *"projects describe"*) echo 123 ;;
  *"providers describe"*attributeCondition*) printf '%s\\n' "$FAKE_CONDITION" ;;
  *"providers describe"*attributeMapping*) printf '%s\\n' "$FAKE_MAPPING" ;;
  *"providers describe"*) [ -n "$FAKE_PROVIDER_EXISTS" ] || exit 1 ;;
  *"service-accounts get-iam-policy"*) [ -z "${FAKE_POLICY_FAIL:-}" ] || exit 1; printf '%s\\n' "$FAKE_POLICY" ;;
esac
"""
POOL = "projects/123/locations/global/workloadIdentityPools/github"
WORKFLOW_MEMBER = f"principalSet://iam.googleapis.com/{POOL}/attribute.workflow_ref/{DEPLOY_WORKFLOW}"
REPO_MEMBER = f"principalSet://iam.googleapis.com/{POOL}/attribute.repository/bnairn/test-app"
OLD_MAPPING = json.dumps({"attributeMapping": {"google.subject": "assertion.sub",
                                               "attribute.repository": "assertion.repository",
                                               "attribute.ref": "assertion.ref"}})
CURRENT_MAPPING = json.dumps({"attributeMapping": {**json.loads(OLD_MAPPING)["attributeMapping"],
                                                   "attribute.workflow_ref": "assertion.workflow_ref"}})
FAKE_GH = """#!/usr/bin/env bash
printf 'gh %s\\n' "$*" >> "$FAKE_LOG"
case "$*" in
  "api repos/bnairn/test-app --jq .id") echo 42 ;;
esac
"""
FAKE_GIT = "#!/usr/bin/env bash\necho abc1234\n"


def _run_setup(tmp_path: Path, condition: str | None, mapping: str = CURRENT_MAPPING,
               policy: str = "{}", policy_fail: bool = False) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run the rendered infra/setup.sh with fake gcloud, gh and git; return the run and the commands it called.
    `condition` None means no provider yet; `mapping` and `policy` are what gcloud reports for an existing
    provider's attribute mapping and the deployer's IAM policy. `policy_fail` makes get-iam-policy exit 1."""
    app = tmp_path / "app"
    _render_app(_answers("work", "test_app"), app)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("gcloud", FAKE_GCLOUD), ("gh", FAKE_GH), ("git", FAKE_GIT)):
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    log = tmp_path / "calls.log"
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_LOG": str(log),
           "FAKE_PROVIDER_EXISTS": "" if condition is None else "1", "FAKE_CONDITION": condition or "",
           "FAKE_MAPPING": mapping, "FAKE_POLICY": policy, "FAKE_POLICY_FAIL": "1" if policy_fail else ""}
    proc = subprocess.run(["bash", "infra/setup.sh"], check=False, cwd=app, env=env, capture_output=True, text=True,
                          timeout=60)
    return proc, log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _calls(calls: list[str], verb: str) -> list[str]:
    return [c for c in calls if f"workload-identity-pools providers {verb}" in c]


@pytest.mark.skipif(sys.platform == "win32", reason="runs bash")
def test_setup_sh_creates_a_new_provider_with_the_condition(tmp_path):
    proc, calls = _run_setup(tmp_path, None)
    assert proc.returncode == 0, proc.stderr
    (create,) = _calls(calls, "create-oidc")
    assert create.endswith(f"--attribute-condition {OUR_CLAUSE}")
    assert not _calls(calls, "update-oidc")
    assert any("gh variable set WIF_PROVIDER" in c for c in calls)


@pytest.mark.skipif(sys.platform == "win32", reason="runs bash")
def test_setup_sh_updates_only_its_own_clause_of_an_existing_provider(tmp_path):
    old = f"({OTHER_CLAUSE}) || (assertion.repository=='bnairn/test-app' && assertion.ref=='refs/heads/main')"
    proc, calls = _run_setup(tmp_path, old)
    assert proc.returncode == 0, proc.stderr
    (update,) = _calls(calls, "update-oidc")
    assert update.endswith(f"--attribute-condition ({OUR_CLAUSE}) || ({OTHER_CLAUSE})")
    assert not _calls(calls, "create-oidc")


@pytest.mark.skipif(sys.platform == "win32", reason="runs bash")
def test_setup_sh_leaves_a_current_condition_alone(tmp_path):
    proc, calls = _run_setup(tmp_path, f"({OUR_CLAUSE}) || ({OTHER_CLAUSE})")
    assert proc.returncode == 0, proc.stderr
    assert not _calls(calls, "update-oidc") and not _calls(calls, "create-oidc")


@pytest.mark.skipif(sys.platform == "win32", reason="runs bash")
def test_setup_sh_stops_on_a_clause_it_cant_attribute(tmp_path):
    proc, calls = _run_setup(tmp_path, f"({OTHER_CLAUSE}) || assertion.repository_owner == 'bnairn'")
    assert proc.returncode != 0
    assert "can't tell whose this clause is" in proc.stderr
    assert not _calls(calls, "update-oidc") and not _calls(calls, "create-oidc")
    assert not any("workloadIdentityUser" in c for c in calls)


def _bindings(calls: list[str], verb: str) -> list[str]:
    """The members of the deployer's workloadIdentityUser bindings that setup.sh added or removed."""
    return [c.split("--member ", 1)[1].split()[0] for c in calls
            if f"service-accounts {verb}-iam-policy-binding" in c and "workloadIdentityUser" in c]


def test_setup_sh_binds_the_deployer_to_the_deploy_workflow(tmp_path):
    """The binding itself carries the workflow pin, so a looser provider in the shared pool can't use it."""
    _render_app(_answers("work", "test_app"), tmp_path)
    setup = (tmp_path / "infra/setup.sh").read_text(encoding="utf-8")
    assert '/attribute.workflow_ref/${DEPLOY_WORKFLOW}" >/dev/null' in setup
    # Every add-iam-policy-binding that grants workloadIdentityUser binds the workflow_ref member.
    grants = re.findall(r"add-iam-policy-binding \"\$DEPLOY_SA\" --role roles/iam\.workloadIdentityUser \\\n"
                        r"\s+--member \"([^\"]+)\"", setup)
    assert grants == ["principalSet://iam.googleapis.com/${POOL}/attribute.workflow_ref/${DEPLOY_WORKFLOW}"]


@pytest.mark.skipif(sys.platform == "win32", reason="runs bash")
def test_setup_sh_new_provider_maps_workflow_ref_and_binds_it(tmp_path):
    proc, calls = _run_setup(tmp_path, None)
    assert proc.returncode == 0, proc.stderr
    (create,) = _calls(calls, "create-oidc")
    assert ("--attribute-mapping google.subject=assertion.sub,attribute.repository=assertion.repository,"
            "attribute.ref=assertion.ref,attribute.workflow_ref=assertion.workflow_ref ") in create
    assert _bindings(calls, "add") == [WORKFLOW_MEMBER]
    assert _bindings(calls, "remove") == []


@pytest.mark.skipif(sys.platform == "win32", reason="runs bash")
def test_setup_sh_moves_an_existing_app_to_the_workflow_binding(tmp_path):
    """An app set up before this: the provider gains the attribute and the repository-wide binding goes."""
    policy = json.dumps({"bindings": [{"role": "roles/iam.workloadIdentityUser", "members": [REPO_MEMBER]}]})
    proc, calls = _run_setup(tmp_path, f"({OUR_CLAUSE}) || ({OTHER_CLAUSE})", mapping=OLD_MAPPING, policy=policy)
    assert proc.returncode == 0, proc.stderr
    (update,) = _calls(calls, "update-oidc")
    assert update.endswith("--attribute-mapping google.subject=assertion.sub,attribute.repository=assertion.repository,"
                           "attribute.ref=assertion.ref,attribute.workflow_ref=assertion.workflow_ref")
    assert _bindings(calls, "add") == [WORKFLOW_MEMBER]
    assert _bindings(calls, "remove") == [REPO_MEMBER]
    # The new binding is in place before the old one is removed.
    adds = [i for i, c in enumerate(calls) if "add-iam-policy-binding" in c and "workloadIdentityUser" in c]
    removes = [i for i, c in enumerate(calls) if "remove-iam-policy-binding" in c]
    assert adds[0] < removes[0]


@pytest.mark.skipif(sys.platform == "win32", reason="runs bash")
def test_setup_sh_stops_when_the_deployer_iam_policy_cannot_be_read(tmp_path):
    """A failed get-iam-policy must stop the script: otherwise the repository-wide binding stays with no message."""
    policy = json.dumps({"bindings": [{"role": "roles/iam.workloadIdentityUser", "members": [REPO_MEMBER]}]})
    proc, calls = _run_setup(tmp_path, None, policy=policy, policy_fail=True)
    assert proc.returncode != 0
    assert "could not read the IAM policy" in proc.stderr
    assert _bindings(calls, "add") == [WORKFLOW_MEMBER]
    assert _bindings(calls, "remove") == []
    assert not any("artifacts repositories add-iam-policy-binding" in c for c in calls)
    assert not any(c.startswith("gh variable set") for c in calls)


@pytest.mark.skipif(sys.platform == "win32", reason="runs bash")
def test_setup_sh_stops_on_a_mapping_it_cant_keep(tmp_path):
    mapping = json.dumps({"attributeMapping": {"google.subject": "assertion.sub",
                                               "attribute.workflow_ref": "assertion.job_workflow_ref"}})
    old = "assertion.repository=='bnairn/test-app' && assertion.ref=='refs/heads/main'"
    proc, calls = _run_setup(tmp_path, old, mapping=mapping)
    assert proc.returncode != 0
    assert "attribute mapping" in proc.stderr
    # Nothing changed: not the condition either, though it needed an update.
    assert not _calls(calls, "update-oidc") and not _calls(calls, "create-oidc")
    assert not any("workloadIdentityUser" in c for c in calls)
