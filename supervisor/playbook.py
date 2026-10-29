"""The known-failure playbook: Markdown written by humans, matched by machines.

Format (playbook/failures.md): one `## title` per incident, then bullets
`- Symptoms:`, `- Cause:`, `- Fix:`, `- Source:`. Symptoms come first on purpose
so a small model, or the keyword matcher here, can find an entry from what the
operator sees.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .rules import Finding

_FIELD = re.compile(r"^- (Symptoms|Cause|Fix|Source)[^:]*:\s*(.*)$", re.I)


@dataclass
class Entry:
    title: str
    fields: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return (self.title + " " + " ".join(self.fields.values())).lower()

    def __str__(self) -> str:
        out = [f"## {self.title}"]
        out += [f"- {k}: {v}" for k, v in self.fields.items()]
        return "\n".join(out)


def load(path: str | Path) -> list[Entry]:
    entries: list[Entry] = []
    current: Entry | None = None
    key: str | None = None
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            current = Entry(line[3:].strip())
            entries.append(current)
            key = None
            continue
        if current is None:
            continue
        m = _FIELD.match(line)
        if m:
            key = m.group(1).capitalize()
            current.fields[key] = m.group(2).strip()
        elif key and line.startswith("  ") and line.strip():
            current.fields[key] += " " + line.strip()   # wrapped continuation line
    return entries


def match(finding: Finding, entries: list[Entry], limit: int = 3, min_hits: int = 2) -> list[Entry]:
    """Entries sharing at least `min_hits` keywords with the finding, best first.

    One shared word is noise: "depth" alone pulled the ZED-depth and phantom-landmark
    entries onto a frozen-altimeter finding (run 12) and the model then echoed them."""
    scored = []
    for entry in entries:
        score = sum(1 for kw in finding.keywords if kw.lower() in entry.text)
        if score >= min_hits:
            scored.append((score, entry))
    scored.sort(key=lambda s: -s[0])
    return [e for _, e in scored[:limit]]
