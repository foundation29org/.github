#!/usr/bin/env python3
"""Generate and sync an AGENTS.md in every repository of a GitHub organization.

No AI is involved. Each AGENTS.md is built from:

* the repository settings (name, description, topics, language, default branch);
* the CI workflow: jobs that call the organization's shared reusable workflows become
  verified setup, build and test commands, read from the inputs of each job;
* a common template with the organization's working agreement (templates/agents-md/common.md);
* the sample config files in the repository, to explain how to configure a local run.

Only the blocks between ``<!-- agents-md:begin <id> -->`` and ``<!-- agents-md:end <id> -->``
are managed. A new run replaces them and keeps everything else in the file, so
the team can add its own sections without losing them.

Usage:
  python3 scripts/agents_md.py run              # every repo of $ORG (DRY_RUN=true by default)
  REPOS=a,b python3 scripts/agents_md.py run    # only some repos
  python3 scripts/agents_md.py local <dir> [--name N] [--description D]   # one local checkout

Environment: OWNER (organization or personal account; ORG also works), GH_TOKEN (or `gh auth token`),
DRY_RUN (default true), REPOS, PUSHED_WITHIN_DAYS and TOPIC (filters for accounts with many repos),
OUT_DIR (default out/agents-md), CONFIG (default config/agents-md.yml).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import posixpath
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"
FILE = "AGENTS.md"
TODO = "TODO(agent)"

# ---------------------------------------------------------------------------
# Sources: the GitHub API or a local checkout
# ---------------------------------------------------------------------------


class ApiSource:
    def __init__(self, org: str, repo: dict, token: str):
        self.org, self.repo, self.token = org, repo, token
        self.ref = repo["default_branch"]

    def meta(self) -> dict:
        r = self.repo
        return {
            "name": r["name"],
            "full_name": r["full_name"],
            "description": r.get("description") or "",
            "topics": r.get("topics") or [],
            "language": r.get("language") or "",
            "default_branch": r["default_branch"],
            "homepage": r.get("homepage") or "",
        }

    def list_dir(self, path: str) -> list[str]:
        data = gh(self.token, "GET", f"/repos/{self.repo['full_name']}/contents/{quote(path)}?ref={quote(self.ref)}", missing_ok=True)
        if not isinstance(data, list):
            return []
        return [d["name"] for d in data]

    def read(self, path: str) -> str | None:
        data = gh(self.token, "GET", f"/repos/{self.repo['full_name']}/contents/{quote(path)}?ref={quote(self.ref)}", missing_ok=True)
        if not isinstance(data, dict) or data.get("type") != "file":
            return None
        return base64.b64decode(data.get("content", "")).decode("utf-8", errors="replace")


class LocalSource:
    def __init__(self, path: Path, meta: dict):
        self.path, self._meta = path, meta

    def meta(self) -> dict:
        return self._meta

    def list_dir(self, path: str) -> list[str]:
        p = self.path / path
        return sorted(x.name for x in p.iterdir()) if p.is_dir() else []

    def read(self, path: str) -> str | None:
        p = self.path / path
        return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None


def quote(path: str) -> str:
    return urllib.parse.quote(path, safe="/")


def gh(token: str, method: str, path: str, body: dict | None = None, missing_ok: bool = False):
    url = path if path.startswith("http") else API + path
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        if missing_ok and e.code in (404, 409):
            return None
        raise RuntimeError(f"{method} {path} -> {e.code}: {e.read().decode()[:300]}") from None


def paginate(token: str, path: str) -> list:
    items, page = [], 1
    sep = "&" if "?" in path else "?"
    while True:
        batch = gh(token, "GET", f"{path}{sep}per_page=100&page={page}")
        items += batch
        if len(batch) < 100:
            return items
        page += 1


# ---------------------------------------------------------------------------
# Facts: what the repository tells us
# ---------------------------------------------------------------------------


@dataclass
class Project:
    """One buildable unit, usually one CI job."""

    kind: str                      # angular | node | python | docker
    workdir: str = "."
    verified_by: str = ""          # "<workflow file> → job <name>" when CI runs it
    inputs: dict = field(default_factory=dict)
    scripts: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


@dataclass
class Facts:
    meta: dict
    projects: list[Project]
    workflows: list[str]
    own_ci: dict  # workflow file -> commands its jobs run (workflows that do not use the shared ones)
    claude_md: str | None
    existing: str | None
    samples: list[str] = field(default_factory=list)  # sample config files to copy for a local run


def norm(*parts: str) -> str:
    kept = [x for x in parts if x and x != "."]
    return posixpath.normpath(posixpath.join(*kept)) if kept else "."


SAMPLE_FILE = re.compile(r"(\.sample|\.example|\.template)$|^\.?env\.(example|sample|template)$", re.I)
START_SCRIPTS = ("dev", "servedev", "serve", "start")  # first one found is how to run it locally

CI_CMD = re.compile(r"^(npm|npx|pnpm|yarn|node|pytest|python3?|ruff|pip3?|uv|poetry|docker|dotnet|go|make|mvn|gradle)\b")


def load_yaml(text: str | None) -> dict:
    if not text:
        return {}
    try:
        data = yaml.safe_load(text)
        return data if isinstance(data, dict) else {}
    except yaml.YAMLError:
        return {}


def gather(src, cfg: dict) -> Facts:
    shared = cfg["shared_workflows_repo"].lower() + "/.github/workflows/"
    projects: list[Project] = []
    workflows = [f for f in src.list_dir(".github/workflows") if f.endswith((".yml", ".yaml"))]

    own_ci: dict[str, list[str]] = {}
    for wf in workflows:
        doc = load_yaml(src.read(f".github/workflows/{wf}"))
        triggers = doc.get("on", doc.get(True, {}))  # PyYAML reads a bare `on:` key as True
        on_code = isinstance(triggers, (dict, list, str)) and any(
            t in (triggers if not isinstance(triggers, str) else [triggers]) for t in ("pull_request", "push"))
        for job_id, job in (doc.get("jobs") or {}).items():
            uses = str((job or {}).get("uses", ""))
            if shared not in uses.lower():
                if on_code:
                    found = own_ci.setdefault(wf, [])
                    for svc in ((job or {}).get("services") or {}).values():
                        image = (svc or {}).get("image") if isinstance(svc, dict) else svc
                        if image and f"service: {image}" not in found:
                            found.append(f"service: {image}")
                    for step in (job or {}).get("steps") or []:
                        uses_step = str((step or {}).get("uses", ""))
                        w = (step or {}).get("with") or {}
                        for action, key, label in (("actions/setup-node", "node-version", "Node.js"),
                                                   ("actions/setup-python", "python-version", "Python")):
                            if uses_step.startswith(action) and w.get(key) and f"runtime: {label} {w[key]}" not in found:
                                found.append(f"runtime: {label} {w[key]}")
                        run = str((step or {}).get("run", "")).strip()
                        for line in run.splitlines():
                            line = line.strip()
                            if CI_CMD.search(line) and line not in own_ci.setdefault(wf, []):
                                own_ci[wf].append(line)
                continue
            name = uses.lower().split(shared, 1)[1].split("@", 1)[0]
            kind = {"angular-ci.yml": "angular", "node-ci.yml": "node", "python-ci.yml": "python",
                    "docker-build.yml": "docker"}.get(name)
            if not kind:
                continue
            inputs = (job or {}).get("with") or {}
            workdir = norm(str(inputs.get("working-directory", inputs.get("context", "."))))
            projects.append(Project(kind, workdir, f"`.github/workflows/{wf}` → job `{job_id}`", inputs))

    if not projects:  # no shared CI: fall back to what the files say (not verified)
        if src.read("angular.json"):
            projects.append(Project("angular"))
        elif src.read("package.json"):
            projects.append(Project("node"))
        if src.read("requirements.txt") or src.read("pyproject.toml"):
            projects.append(Project("python"))
        if src.read("Dockerfile"):
            projects.append(Project("docker"))

    for p in projects:
        if p.kind in ("angular", "node"):
            pkg = src.read(norm(p.workdir, "package.json"))
            try:
                data = json.loads(pkg) if pkg else {}
            except json.JSONDecodeError:
                data = {}
            p.scripts = data.get("scripts") or {}
            if not p.inputs.get("node-version") and not p.inputs.get("node-version-file"):
                nvm = src.read(norm(p.workdir, ".nvmrc"))
                engines = (data.get("engines") or {}).get("node")
                if nvm:
                    p.notes.append(f"Node.js version: `{nvm.strip()}` (from `.nvmrc`)")
                elif engines:
                    p.notes.append(f"Node.js version: `{engines}` (from `package.json` engines)")
        if p.kind == "python" and not p.verified_by and src.read("pyproject.toml") and not src.read("requirements.txt"):
            p.inputs.setdefault("requirements-file", "")
            p.inputs.setdefault("extra-install", ".")

    # With the shared CI in place, other workflows (deploys, scans) would only add noise.
    own_ci = {} if any(p.verified_by for p in projects) else {
        wf: c[:14] for wf, c in own_ci.items() if any(not x.startswith(("runtime:", "service:")) for x in c)}
    samples: list[str] = []
    for d in dict.fromkeys(["."] + [p.workdir for p in projects if p.kind != "docker"]):
        for f in sorted(src.list_dir(d)):
            if SAMPLE_FILE.search(f):
                path = norm(d, f)
                if path not in samples:
                    samples.append(path)
    return Facts(src.meta(), projects, workflows, own_ci, src.read("CLAUDE.md"), src.read(FILE), samples)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def block(block_id: str, body: str) -> str:
    # Blank lines around the body keep the file valid for Prettier and markdownlint.
    return f"<!-- agents-md:begin {block_id} -->\n\n{body.strip()}\n\n<!-- agents-md:end {block_id} -->"


def flag(inputs: dict, key: str, default: bool) -> bool:
    v = inputs.get(key, default)
    return v if isinstance(v, bool) else str(v).strip().lower() == "true"


def render_overview(meta: dict) -> str:
    lines = [f"# {meta['name']}", ""]
    if meta["description"]:
        lines += [f"> {meta['description']}", ""]
    facts = [f"- Repository: `{meta.get('full_name') or meta['name']}`"]
    if meta.get("language"):
        facts.append(f"- Main language: {meta['language']}")
    if meta.get("topics"):
        facts.append("- Topics: " + ", ".join(f"`{t}`" for t in meta["topics"]))
    if meta.get("homepage"):
        facts.append(f"- Deployed at: {meta['homepage']}")
    facts.append(f"- Default branch: `{meta['default_branch']}` (protected: changes only through pull requests)")
    return "\n".join(lines + facts)


def npm_lines(p: Project) -> list[str]:
    i, out = p.inputs, []
    version = i.get("node-version-file") and f"the version in `{i['node-version-file']}`" or f"Node.js {i.get('node-version', '22')}"
    if p.verified_by:
        out.append(f"- Runtime: {version}")
    out += [f"- {n}" for n in p.notes]
    install = "npm ci --legacy-peer-deps" if flag(i, "legacy-peer-deps", False) else "npm ci"
    out.append(f"- Install dependencies: `{install}`")
    if flag(i, "legacy-peer-deps", False):
        out.append("  - `--legacy-peer-deps` is a temporary workaround for a peer dependency conflict. Do not remove it until the conflict is solved.")
    if p.kind == "angular" and flag(i, "copy-env-samples", False):
        d = i.get("env-samples-dir", "src/environments")
        out.append(f"- Create the environment files from the samples (fake values, enough to build): "
                   f"`for f in {d}/*.sample; do cp -n \"$f\" \"${{f%.sample}}\"; done`")
    if p.kind == "node" and flag(i, "copy-config-samples", False):
        d = norm(str(i.get("config-samples-dir", ".")))
        glob = "*.sample" if d == "." else f"{d}/*.sample"
        out.append(f"- Create the config files from the samples: `for f in {glob}; do cp -n \"$f\" \"${{f%.sample}}\"; done`")
    used = set()
    if flag(i, "run-lint", False):
        out.append("- Lint: `npm run lint`"); used.add("lint")
    if flag(i, "run-test", False):
        s = i.get("test-script", "test"); used.add(s)
        out.append(f"- Test: `npm run {s}`")
    if p.verified_by and (p.kind == "angular" or flag(i, "run-build", False)):
        s = i.get("build-script", "build"); used.add(s)
        out.append(f"- Build: `npm run {s}`")
    if p.kind == "node" and p.verified_by and flag(i, "syntax-check", True):
        out.append("- Syntax check: CI runs `node --check` on every `.js`, `.cjs` and `.mjs` file outside `node_modules`.")
    if not p.verified_by:
        for s in ("lint", "test", "build"):
            if s in p.scripts:
                out.append(f"- {s.capitalize()}: `npm run {s}`"); used.add(s)
    start = next((s for s in START_SCRIPTS if s in p.scripts), None)
    if start:
        out.append(f"- Start it locally: `{'npm start' if start == 'start' else 'npm run ' + start}`"); used.add(start)
    others = [s for s in p.scripts if s not in used]
    if others:
        out.append("- Other npm scripts: " + ", ".join(f"`{s}`" for s in others[:12]) + (" …" if len(others) > 12 else ""))
    return out


def python_lines(p: Project) -> list[str]:
    i, out = p.inputs, []
    if p.verified_by:
        out.append(f"- Runtime: Python {i.get('python-version', '3.12')}")
    req = i.get("requirements-file", "requirements.txt")
    if req:
        out.append(f"- Install dependencies: `pip install -r {req}`")
    if i.get("extra-install"):
        out.append(f"- Extra install: `pip install {i['extra-install']}`")
    if flag(i, "compile-check", True):
        out.append("- Syntax check: `python -m compileall -q .`")
    if flag(i, "run-ruff", False):
        out.append("- Lint: `ruff check .`")
    if flag(i, "run-pytest", False):
        out.append(f"- Test: `pytest {i.get('pytest-args', '')}`".rstrip("` ") + "`")
    return out


def docker_lines(p: Project) -> list[str]:
    i = p.inputs
    cmd = "docker build"
    if i.get("dockerfile"):
        cmd += f" -f {i['dockerfile']}"
    if i.get("target"):
        cmd += f" --target {i['target']}"
    cmd += f" {p.workdir}"
    return [f"- Build the image: `{cmd}`"]


LABELS = {"angular": "Angular app", "node": "Node.js", "python": "Python", "docker": "Docker image"}


def render_commands(facts: Facts) -> str:
    out = ["## Setup, build and test commands", ""]
    if not facts.projects and not facts.own_ci:
        out += ["This repository has no CI workflow, and no `package.json`, `requirements.txt`, `pyproject.toml` or "
                "`Dockerfile` at its root. Check the README for how to work with it."]
        return "\n".join(out + local_setup_lines(facts))
    verified = any(p.verified_by for p in facts.projects)
    if verified:
        out.append("These commands are the ones CI runs on every pull request, so they are known to work in a clean "
                   "environment. Run them before opening a pull request.")
    elif facts.own_ci:
        out.append("This repository has its own CI workflow. The commands it runs are listed below: run them before "
                   "opening a pull request.")
    else:
        out.append("⚠️ No CI workflow runs these commands yet: they come from the files in the repository and are not "
                   "verified.")
    for wf, cmds in facts.own_ci.items():
        out += ["", f"### Commands in `.github/workflows/{wf}`", ""]
        for c in cmds:
            if c.startswith("runtime: "):
                out.append(f"- Runtime: {c[9:]}")
            elif c.startswith("service: "):
                out.append(f"- CI starts a `{c[9:]}` service container for the tests")
            else:
                out.append(f"- `{c}`")
    for p in facts.projects:
        title = LABELS[p.kind] + (f" in `{p.workdir}`" if p.workdir != "." else "")
        if not p.verified_by and facts.own_ci:
            title += " (from the repository files)"
        out += ["", f"### {title}", ""]
        if p.verified_by:
            out.append(f"Verified by CI: {p.verified_by}.")
        if p.workdir != "." and p.kind != "docker":
            out.append(f"Run the commands from `{p.workdir}`.")
        if p.verified_by or p.workdir != ".":
            out.append("")
        lines = {"angular": npm_lines, "node": npm_lines, "python": python_lines, "docker": docker_lines}[p.kind](p)
        if facts.own_ci and not p.verified_by and p.kind in ("angular", "node"):
            lines = [x for x in lines if x.startswith(("- Node.js version", "- Start it locally"))]
            scripts = list(p.scripts)
            if scripts:
                lines.append("- npm scripts: " + ", ".join(f"`{s}`" for s in scripts[:12]) + (" …" if len(scripts) > 12 else ""))
        out += lines
    if verified and not any(flag(p.inputs, "run-test", False) or flag(p.inputs, "run-pytest", False)
                            for p in facts.projects if p.verified_by):
        out += ["", "CI does not run automated tests for this repository yet."]
        if any("test" in p.scripts for p in facts.projects if p.verified_by):
            out.append("`package.json` has a `test` script, but CI does not run it: it may need a database, network access "
                       "or secrets. Check what it needs before relying on it.")
    return "\n".join(out + local_setup_lines(facts))


def local_setup_lines(facts: Facts) -> list[str]:
    if not facts.samples:
        return []
    out = ["", "### Local configuration", "",
           "The real configuration is not in the repository. Create it from these sample files and never commit it:", ""]
    for f in facts.samples:
        name = posixpath.basename(f)
        if name.lower().endswith(".sample"):  # the organization's convention: config.js.sample -> config.js
            out.append(f"- `{f}` → `{f[:-len('.sample')]}`")
        elif name.lower().startswith(".env."):
            out.append(f"- `{f}` → `{posixpath.join(posixpath.dirname(f), '.env')}`")
        else:
            out.append(f"- `{f}`: see how the code loads it before you create the real file")
    out += ["", "The sample files only show which values are needed. Ask the team where the real values come from "
            "(for example, which Azure Key Vault): do not guess them and do not use production values."]
    return out


# Sections with a TODO(agent) placeholder that earlier versions wrote. Untouched ones are removed;
# anything a person or an agent wrote in them stays.
OLD_TODO_SECTIONS = [('Project overview', ['TODO(agent): in three to six bullets, explain what this project does, who uses it, and which other repositories, APIs or Azure services it talks to. Use the README and the code, not guesses.', 'TODO(agent): in three to six bullets, explain what this project does, who uses it, and which other repositories, APIs or Azure services it talks to. Use the README and the code, not guesses. Fill this in the first time you need to understand what the project does.', 'TODO(agent): in three to six bullets, explain what this project does, who uses it, and which other repositories, APIs or Azure services it talks to. Use the README and the code, not guesses. Fill this in as soon as you learn it, even if your task did not succeed.']), ('Project structure and entry points', ['TODO(agent): list the entry points (for example `src/main.ts`, `server.js`, `app.py`), the main folders and what lives in each, and the files that are most often changed.', 'TODO(agent): list the entry points (for example `src/main.ts`, `server.js`, `app.py`), the main folders and what lives in each, and the files that are most often changed. Fill this in the first time you look for where something lives in the code.', 'TODO(agent): list the entry points (for example `src/main.ts`, `server.js`, `app.py`), the main folders and what lives in each, and the files that are most often changed. Fill this in as soon as you learn it, even if your task did not succeed.']), ('Running locally', ['TODO(agent): explain how to start the project on a developer machine, which environment variables or config files it needs (names only, never values) and which external services must be reachable.', 'TODO(agent): explain how to start the project on a developer machine, which environment variables or config files it needs (names only, never values) and which external services must be reachable. Fill this in the first time you get the project running.', 'TODO(agent): explain how to start the project on a developer machine, which environment variables or config files it needs (names only, never values) and which external services must be reachable. Fill this in as soon as you find out what the project needs to run, even if you could not start it: then also list what was missing.']), ('Code style and conventions', ['TODO(agent): note the conventions that the code follows and a linter does not enforce: naming, folder layout, state management, error handling, translations.', 'TODO(agent): note the conventions that the code follows and a linter does not enforce: naming, folder layout, state management, error handling, translations. Fill this in the first time you change code here.', 'TODO(agent): note the conventions that the code follows and a linter does not enforce: naming, folder layout, state management, error handling, translations. Fill this in as soon as you learn it, even if your task did not succeed.']), ('Testing instructions', ['TODO(agent): explain how to add and run tests for a change, and what to check by hand when there are no automated tests.', 'TODO(agent): explain how to add and run tests for a change, and what to check by hand when there are no automated tests. Fill this in the first time you add or run a test.', 'TODO(agent): explain how to add and run tests for a change, and what to check by hand when there are no automated tests. Fill this in as soon as you learn it, even if your task did not succeed.'])]


def render_new(facts: Facts, common: str) -> str:
    parts = [block("overview", render_overview(facts.meta)),
             block("commands", render_commands(facts)),
             block("common", common)]
    return "\n\n".join(parts) + "\n"


BLOCK_RE = r"<!-- agents-md:begin {id} -->.*?<!-- agents-md:end {id} -->"


def merge(existing: str, facts: Facts, common: str) -> str:
    """Replace the managed blocks in an existing file; append the missing ones."""
    text = existing.rstrip() + "\n"
    for title, texts in OLD_TODO_SECTIONS:
        for t in texts:
            text = re.sub(rf"^## {re.escape(title)}\n\n{re.escape(t)}\n+", "", text, flags=re.M)
    blocks = {"overview": render_overview(facts.meta), "commands": render_commands(facts), "common": common}
    has_markers = "<!-- agents-md:begin" in existing
    for bid, body in blocks.items():
        pattern = re.compile(BLOCK_RE.format(id=bid), re.S)
        if pattern.search(text):
            text = pattern.sub(lambda _m, b=block(bid, body): b, text)
        elif bid == "overview":
            # A generated file gets its title back at the top; a hand-written one keeps its own.
            if has_markers:
                text = block(bid, body) + "\n\n" + text
        else:
            text = text.rstrip() + "\n\n" + block(bid, body) + "\n"
    return text


def build(facts: Facts, common: str) -> str:
    return merge(facts.existing, facts, common) if facts.existing else render_new(facts, common)


def notes_for(facts: Facts, content: str) -> list[str]:
    notes = []
    if facts.claude_md is not None and "@AGENTS.md" not in facts.claude_md:
        notes.append("CLAUDE.md exists and does not import AGENTS.md: Claude Code will not read AGENTS.md")
    if not any(p.verified_by for p in facts.projects):
        notes.append("own CI workflow" if facts.own_ci else "no CI: commands not verified")
    todos = len(re.findall(r"^TODO\(agent\)", content, re.M))
    if todos:
        notes.append(f"{todos} TODO(agent)")
    return notes


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def load_cfg() -> tuple[dict, str]:
    cfg = yaml.safe_load((ROOT / os.environ.get("CONFIG", "config/agents-md.yml")).read_text())
    common = (ROOT / "templates/agents-md/common.md").read_text()
    for k, v in (cfg.get("template_values") or {}).items():
        common = common.replace("{{" + k + "}}", str(v))
    return cfg, common.strip()


def cmd_local(args) -> None:
    cfg, common = load_cfg()
    path = Path(args.dir).resolve()
    meta = {"name": args.name or path.name, "full_name": args.name or path.name, "description": args.description or "",
            "topics": [], "language": "", "default_branch": args.branch, "homepage": ""}
    facts = gather(LocalSource(path, meta), cfg)
    content = build(facts, common)
    if args.out:
        Path(args.out).write_text(content)
    else:
        sys.stdout.write(content)
    print(f"ℹ️ {meta['name']}: " + "; ".join(notes_for(facts, content) or ["ok"]), file=sys.stderr)


def open_pr(token: str, cfg: dict, repo: dict, content: str, remerge) -> str:
    """Commit AGENTS.md to the sync branch and open (or reuse) a draft pull request.

    If a pull request from the sync branch is still open, the branch is updated in place:
    only the managed blocks change, so edits made in that pull request are kept.
    """
    full, base = repo["full_name"], repo["default_branch"]
    pr_cfg = cfg["pull_request"]
    branch = pr_cfg["branch"]
    owner = full.split("/")[0]
    open_prs = gh(token, "GET", f"/repos/{full}/pulls?state=open&head={quote(owner)}:{quote(branch)}") or []
    branch_exists = gh(token, "GET", f"/repos/{full}/git/ref/heads/{quote(branch)}", missing_ok=True)
    if not open_prs:
        head_sha = gh(token, "GET", f"/repos/{full}/git/ref/heads/{quote(base)}")["object"]["sha"]
        if branch_exists:
            gh(token, "PATCH", f"/repos/{full}/git/refs/heads/{quote(branch)}", {"sha": head_sha, "force": True})
        else:
            gh(token, "POST", f"/repos/{full}/git/refs", {"ref": f"refs/heads/{branch}", "sha": head_sha})
    current = gh(token, "GET", f"/repos/{full}/contents/{FILE}?ref={quote(branch)}", missing_ok=True)
    if open_prs and isinstance(current, dict) and current.get("content"):
        content = remerge(base64.b64decode(current["content"]).decode("utf-8", errors="replace"))
        if base64.b64decode(current["content"]).decode("utf-8", errors="replace") == content:
            return open_prs[0]["html_url"]
    body = {"message": pr_cfg["commit_message"], "branch": branch,
            "content": base64.b64encode(content.encode()).decode()}
    if isinstance(current, dict) and current.get("sha"):
        body["sha"] = current["sha"]
    gh(token, "PUT", f"/repos/{full}/contents/{FILE}", body)
    if open_prs:
        return open_prs[0]["html_url"]
    pr = gh(token, "POST", f"/repos/{full}/pulls", {"title": pr_cfg["title"], "head": branch, "base": base,
                                                     "body": pr_cfg["body"], "draft": bool(pr_cfg.get("draft", True))})
    if pr_cfg.get("labels"):
        gh(token, "POST", f"/repos/{full}/issues/{pr['number']}/labels", {"labels": pr_cfg["labels"]}, missing_ok=True)
    return pr["html_url"]


def list_repos(token: str, owner: str) -> list:
    """Repos of an organization, or of a personal account when OWNER is a user."""
    account = gh(token, "GET", f"/users/{owner}")
    if account.get("type") == "Organization":
        return paginate(token, f"/orgs/{owner}/repos?type=all")
    me = gh(token, "GET", "/user", missing_ok=True) or {}
    if me.get("login", "").lower() == owner.lower():  # private repos too
        return [r for r in paginate(token, "/user/repos?affiliation=owner") if r["owner"]["login"].lower() == owner.lower()]
    return paginate(token, f"/users/{owner}/repos?type=owner")


def wanted(repo: dict) -> bool:
    """Optional filters for accounts with many repos: PUSHED_WITHIN_DAYS and TOPIC."""
    days = int(os.environ.get("PUSHED_WITHIN_DAYS") or 0)
    if days:
        import datetime as dt
        pushed = dt.datetime.fromisoformat((repo.get("pushed_at") or "1970-01-01T00:00:00Z").replace("Z", "+00:00"))
        if pushed < dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days):
            return False
    topic = (os.environ.get("TOPIC") or "").strip()
    return not topic or topic in (repo.get("topics") or [])


def cmd_run(_args) -> None:
    cfg, common = load_cfg()
    org = os.environ.get("OWNER") or os.environ.get("ORG") or sys.exit("OWNER (organization or user) is required")
    token = os.environ.get("GH_TOKEN") or subprocess.check_output(["gh", "auth", "token"], text=True).strip()
    dry = os.environ.get("DRY_RUN", "true").lower() != "false"
    only = {r.strip() for r in os.environ.get("REPOS", "").split(",") if r.strip()}
    out_dir = Path(os.environ.get("OUT_DIR", "out/agents-md"))
    exclude = set(cfg.get("exclude") or [])

    repos = [r for r in list_repos(token, org)
             if not r["archived"] and not r["fork"] and not r.get("disabled") and r["name"] not in exclude
             and (not only or r["name"] in only) and r.get("size", 1) > 0 and wanted(r)]
    print(f"{'🧪 Dry run' if dry else '🚀 Applying'}: {len(repos)} repos in {org}")

    rows, failed = [], 0
    for repo in sorted(repos, key=lambda r: r["name"].lower()):
        name = repo["name"]
        try:
            facts = gather(ApiSource(org, repo, token), cfg)
            content = build(facts, common)
            notes = notes_for(facts, content)
            if facts.existing == content:
                action, link = "✅ up to date", ""
            else:
                action = "🆕 create" if facts.existing is None else "✏️ update"
                link = ""
                if dry:
                    (out_dir / name).mkdir(parents=True, exist_ok=True)
                    (out_dir / name / FILE).write_text(content)
                else:
                    link = open_pr(token, cfg, repo, content, lambda t, f=facts: merge(t, f, common))
            rows.append((name, action, ", ".join(p.kind for p in facts.projects) or "—", "; ".join(notes), link))
            print(f"  {action:<14} {name}  {link}")
        except Exception as e:  # keep going: one repo must not stop the rest
            failed += 1
            rows.append((name, "❌ error", "", str(e)[:200], ""))
            print(f"  ❌ {name}: {e}", file=sys.stderr)

    summary = [f"## 🤖 AGENTS.md · {org} {'(dry run)' if dry else ''}", "",
               "| Repo | Action | Detected | Notes | PR |", "|---|---|---|---|---|"]
    summary += [f"| {r[0]} | {r[1]} | {r[2]} | {r[3]} | {r[4]} |" for r in rows]
    if dry:
        summary += ["", f"Generated files are in the `agents-md` artifact ({out_dir})."]
    text = "\n".join(summary) + "\n"
    Path("summary.md").write_text(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text)
    if failed:
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="every repo of $ORG (or $REPOS)").set_defaults(func=cmd_run)
    loc = sub.add_parser("local", help="one local checkout")
    loc.add_argument("dir")
    loc.add_argument("--name")
    loc.add_argument("--description")
    loc.add_argument("--branch", default="main")
    loc.add_argument("--out")
    loc.set_defaults(func=cmd_local)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
