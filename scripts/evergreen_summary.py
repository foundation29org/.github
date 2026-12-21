#!/usr/bin/env python3
"""Turn an Evergreen dry-run log into a Markdown table (one row per repo)."""
import re
import sys
from collections import Counter

REASONS = {
    "archived": "📦 Archivado",
    "exempted": "⏭️ Excluido",
    "visibility-filtered": "⏭️ Filtrado por visibilidad",
    "created after filter": "⏭️ Filtrado por fecha",
}

rows, current, pending_config = {}, None, False
for raw in open(sys.argv[1], encoding="utf-8", errors="replace"):
    line = raw.rstrip("\n")
    m = re.match(r"Skipping (\S+/\S+) \((.+)\)", line)
    if m:
        repo, reason = m.groups()
        if "dependabot file already exists" in reason:
            rows[repo] = ("✅ Ya tiene Dependabot", "")
        else:
            rows[repo] = (REASONS.get(reason, "⏭️ " + reason), "")
        current = None
        continue
    m = re.match(r"Checking (\S+/\S+) for compatible package managers", line)
    if m:
        current, pending_config = m.group(1), False
        rows[current] = ("⏳ Ya tiene una PR de Evergreen abierta", "")
        continue
    if current and line.strip() == "Skipping repository":
        rows[current] = ("➖ Sin dependencias que Dependabot entienda", "")
        current = None
        continue
    if current and "Eligible for configuring dependabot" in line:
        rows[current] = ("🔧 Recibirá PR", set())
        pending_config = True
        continue
    if current and pending_config:
        m = re.search(r"package-ecosystem:\s*['\"]?([\w-]+)", line)
        if m:
            rows[current][1].add(m.group(1))

counts = Counter(status for status, _ in rows.values())
print(f"**{len(rows)} repositorios revisados**\n")
for status, n in counts.most_common():
    print(f"- {status}: {n}")
print("\n| Repositorio | Estado | Ecosistemas |\n|---|---|---|")
ORDER = ["🔧", "⏳", "✅", "➖", "⏭️", "📦"]
rank = lambda st: next((i for i, e in enumerate(ORDER) if st.startswith(e)), 99)
for repo in sorted(rows, key=lambda r: (rank(rows[r][0]), r.lower())):
    status, eco = rows[repo]
    print(f"| {repo.split('/', 1)[1]} | {status} | {', '.join(sorted(eco)) if eco else ''} |")
