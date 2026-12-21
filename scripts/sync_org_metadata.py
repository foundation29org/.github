#!/usr/bin/env python3
"""Sync issue types and labels across a GitHub organization.

Usage:
  python3 scripts/sync_org_metadata.py issue-types
  python3 scripts/sync_org_metadata.py labels

Environment:
  GH_TOKEN / GITHUB_TOKEN  Token with Issues write on the repos
                           (and "Issue types" org write for issue-types).
  ORG                      Organization login.
  DRY_RUN=true             Only print what would change.
  PRUNE=true               Labels: also DELETE labels not in labels.yml.
  REPOS=a,b,c              Labels: only these repos (default: all active repos).
  EXCLUDE_REPOS=a,b        Labels: skip these repos (e.g. repos with their own label automation).
  INCLUDE_FORKS=true       Labels: also sync forks (default: skip them).
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
ORG = os.environ.get("ORG", "")
DRY_RUN = os.environ.get("DRY_RUN", "false").lower() == "true"
PRUNE = os.environ.get("PRUNE", "false").lower() == "true"
ONLY_REPOS = [r.strip() for r in os.environ.get("REPOS", "").split(",") if r.strip()]
EXCLUDE = {r.strip().lower() for r in os.environ.get("EXCLUDE_REPOS", "").split(",") if r.strip()}
INCLUDE_FORKS = os.environ.get("INCLUDE_FORKS", "false").lower() == "true"
ROOT = Path(__file__).resolve().parent.parent
SUMMARY = os.environ.get("GITHUB_STEP_SUMMARY")


class ApiError(Exception):
    pass


def api(method: str, path: str, body: dict | None = None):
    """Call the REST API. Returns (json, next_url)."""
    url = path if path.startswith("http") else f"{API}/{path.lstrip('/')}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if TOKEN:
        req.add_header("Authorization", f"Bearer {TOKEN}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read()
            link = resp.headers.get("Link", "")
    except urllib.error.HTTPError as e:
        raise ApiError(f"{method} {url} -> {e.code}: {e.read().decode(errors='replace')[:300]}") from None
    m = re.search(r'<([^>]+)>;\s*rel="next"', link)
    return (json.loads(raw) if raw else None), (m.group(1) if m else None)


def paginate(path: str, key: str | None = None) -> list:
    items, url = [], path
    while url:
        page, url = api("GET", url)
        items.extend(page[key] if key else page)
    return items


def q(name: str) -> str:
    return urllib.parse.quote(name, safe="")


def load(file: str, key: str) -> list[dict]:
    return yaml.safe_load((ROOT / "config" / file).read_text(encoding="utf-8"))[key]


def act(msg: str, method: str, path: str, body: dict | None = None):
    print(f"  {'[dry-run] ' if DRY_RUN else ''}{msg}")
    if not DRY_RUN:
        api(method, path, body)


# ── Issue types ──────────────────────────────────────────────────────────
def sync_issue_types() -> int:
    wanted = load("issue-types.yml", "issue_types")
    existing = {t["name"].lower(): t for t in api("GET", f"orgs/{ORG}/issue-types")[0]}
    changes = 0
    print(f"🧩 Issue types in {ORG}")
    for t in wanted:
        body = {
            "name": t["name"],
            "description": t.get("description"),
            "color": t.get("color"),
            "is_enabled": True,
        }
        cur = existing.get(t["name"].lower())
        if cur is None:
            act(f"➕ create {t['name']}", "POST", f"orgs/{ORG}/issue-types", body)
            changes += 1
        elif (cur.get("name"), cur.get("description"), cur.get("color"), cur.get("is_enabled", True)) != (
            body["name"], body["description"], body["color"], True
        ):
            act(f"✏️ update {t['name']}", "PUT", f"orgs/{ORG}/issue-types/{cur['id']}", body)
            changes += 1
    print(f"  {changes} change(s)")
    write_summary(f"### 🧩 Issue types\n{changes} change(s){' (dry run)' if DRY_RUN else ''}\n")
    return 0


# ── Labels ───────────────────────────────────────────────────────────────
def list_repos() -> list[str]:
    if ONLY_REPOS:
        return [r for r in ONLY_REPOS if r.lower() not in EXCLUDE]
    repos = paginate(f"orgs/{ORG}/repos?per_page=100&type=all")
    return sorted(
        r["name"]
        for r in repos
        if not r.get("archived") and not r.get("disabled") and (INCLUDE_FORKS or not r.get("fork"))
        and r["name"].lower() not in EXCLUDE
    )


def sync_repo_labels(repo: str, wanted: list[dict]) -> int:
    base = f"repos/{ORG}/{repo}/labels"
    current = {l["name"].lower(): l for l in paginate(f"{base}?per_page=100")}
    changes = 0
    for w in wanted:
        body = {"color": w["color"].lstrip("#").lower(), "description": w.get("description", "")}
        cur = current.get(w["name"].lower())
        if cur is None:
            # Rename an old label (keeps it on issues/PRs) before creating a new one.
            alias = next((current[a.lower()] for a in w.get("aliases", []) if a.lower() in current), None)
            if alias is not None:
                act(f"🔤 rename '{alias['name']}' -> '{w['name']}'", "PATCH", f"{base}/{q(alias['name'])}",
                    {"new_name": w["name"], **body})
                current.pop(alias["name"].lower())
            else:
                act(f"➕ create '{w['name']}'", "POST", base, {"name": w["name"], **body})
            current[w["name"].lower()] = {"name": w["name"], **body}
            changes += 1
        elif (cur["name"], cur["color"].lower(), cur.get("description") or "") != (
            w["name"], body["color"], body["description"]
        ):
            act(f"✏️ update '{w['name']}'", "PATCH", f"{base}/{q(cur['name'])}", {"new_name": w["name"], **body})
            changes += 1
    if PRUNE:
        keep = {w["name"].lower() for w in wanted}
        for key, cur in current.items():
            if key not in keep:
                act(f"🗑️ delete '{cur['name']}'", "DELETE", f"{base}/{q(cur['name'])}")
                changes += 1
    return changes


def sync_labels() -> int:
    wanted = load("labels.yml", "labels")
    names = [w["name"].lower() for w in wanted]
    if len(names) != len(set(names)):
        sys.exit("❌ labels.yml has duplicated names")
    repos = list_repos()
    print(f"🏷️ Syncing {len(wanted)} labels in {len(repos)} repos of {ORG}"
          f"{' (dry run)' if DRY_RUN else ''}{' (prune)' if PRUNE else ''}")
    rows, failed = [], 0
    for repo in repos:
        print(f"📁 {repo}")
        try:
            n = sync_repo_labels(repo, wanted)
            rows.append(f"| {repo} | ✅ | {n} |")
        except ApiError as e:
            failed += 1
            print(f"::warning title=Label sync failed::{repo}: {e}")
            rows.append(f"| {repo} | ⚠️ | {e} |")
    write_summary(
        f"### 🏷️ Labels{' (dry run)' if DRY_RUN else ''}\n\n| Repo | Result | Changes |\n|---|---|---|\n"
        + "\n".join(rows) + "\n"
    )
    print(f"Done. {len(repos) - failed} ok, {failed} failed.")
    return 1 if failed else 0


def write_summary(text: str) -> None:
    if SUMMARY:
        with open(SUMMARY, "a", encoding="utf-8") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    if not ORG:
        sys.exit("❌ Set ORG")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "issue-types":
        sys.exit(sync_issue_types())
    if cmd == "labels":
        sys.exit(sync_labels())
    sys.exit(__doc__)
