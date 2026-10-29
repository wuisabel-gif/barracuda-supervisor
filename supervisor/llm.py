"""Optional model backend behind one OpenAI-compatible call (stdlib only).

Works with Ollama on the ground-station laptop (no internet needed) and with
any hosted OpenAI-shaped endpoint. The model sees the snapshot, the rule
findings and the matching playbook entries, and must answer in JSON. Off by
default: the rules alone are useful, the model is the fallback for the case
the rules did not foresee.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Optional

from .playbook import Entry
from .rules import Finding
from .snapshot import Snapshot

SYSTEM = (
    "You are the on-site diagnostician for an autonomous underwater robot during a pool test. "
    "You see one snapshot of its ROS graph, rule-based findings, and playbook entries from past "
    "failures. The playbook entries were retrieved by keyword and are only candidates: reject any "
    "whose symptoms contradict the snapshot (a topic measured at a nonzero rate is NOT silent), and "
    "set playbook_match to null when none fits. The topic rates, payload samples and health flags "
    "are ground truth; reason from them first. A finding of SENSOR_FROZEN or SENSORS_FROZEN, or an "
    "evidence line saying 'payload frozen', means that sensor has FAILED even though its topic "
    "publishes at a normal rate: a rate alone never shows a sensor is fine. Findings are listed most "
    "severe first; a critical finding outranks a warning. Decide what is most likely wrong and the "
    "single best next step. "
    "Never propose publishing to actuator topics. Cite evidence by name. Answer with one JSON "
    'object: {"diagnosis": str, "confidence": "low|medium|high", "recommended_action": str, '
    '"confirm_by": str, "playbook_match": str|null}'
)


def build_prompt(snap: Snapshot, findings: list[Finding], entries: list[Entry]) -> str:
    def describe(s):
        if not s.present:
            return "absent"
        if not s.hz:
            return "present, no messages"
        return f"{s.hz:.1f} Hz" + (", payload frozen (sensor failed)" if s.frozen else "")

    topics = "\n".join(f"  {t}: {describe(s)}" for t, s in sorted(snap.topics.items()))
    health = "\n".join(f"  {t}: {v}" for t, v in sorted(snap.health.items()))
    body = [
        f"Snapshot {snap.time} on {snap.host}, graph_visible={snap.graph_visible}, disk {snap.disk_pct}%",
        "Topics:", topics, "Health flags:", health,
    ]
    sampled = [(t, s) for t, s in sorted(snap.topics.items()) if s.sample]
    if sampled:
        body.append("Sensor payload samples (first and last message seen over 2 s, header stamps removed; "
                    "one body means first == last):")
        for t, s in sampled:
            body += [f"  {t}:", *["    " + l for l in s.sample.splitlines()]]
    rank = {"critical": 0, "warning": 1, "info": 2}
    ordered = sorted(findings, key=lambda f: rank.get(f.severity, 3))
    body += ["Rule findings (most severe first):", *[str(f) for f in ordered]]
    if entries:
        body += ["Playbook entries that may apply:", *[str(e) for e in entries]]
    if snap.logs:
        body += ["Last log lines:", *["  " + l for l in snap.logs[-20:]]]
    return "\n".join(body)


class OpenAICompatible:
    def __init__(self, base_url: str, model: str, api_key: Optional[str] = None,
                 timeout_s: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_s = timeout_s

    def diagnose(self, snap: Snapshot, findings: list[Finding], entries: list[Entry]) -> Optional[dict]:
        payload = {
            "model": self.model,
            "temperature": 0.0,
            "max_tokens": 600,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": build_prompt(snap, findings, entries)},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.base_url + "/chat/completions",
                                     data=json.dumps(payload).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:  # noqa: S310
                raw = json.loads(resp.read())
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError) as exc:
            return {"error": f"model call failed: {exc}"}
        text = raw.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
        answer = parse_json_object(text)
        if answer is None:
            return {"error": "model returned no JSON object", "raw": text[:500]}
        return validate_playbook_match(answer, entries)


def validate_playbook_match(answer: dict, entries: list[Entry]) -> dict:
    """The model echoes whatever title it was shown, or invents one (runs 04 to 12).
    Keep the field only when it names an entry it was actually given."""
    claimed = answer.get("playbook_match")
    if claimed is None:
        return answer
    # Titles compare without the "(injected 09/24)" suffix: the model drops it (run 13).
    key = lambda t: re.sub(r"\s*\(.*\)\s*$", "", t).strip().lower()
    titles = {key(e.title): e.title for e in entries}
    if key(claimed) in titles:
        answer["playbook_match"] = titles[key(claimed)]   # canonical spelling
    else:
        answer["playbook_match_rejected"] = claimed
        answer["playbook_match"] = None
    return answer


def parse_json_object(text: str) -> Optional[dict]:
    """First {...} object in free-form model text, or None."""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None
