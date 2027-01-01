"""A stand-in agent for dry runs of the learning benchmark. No model.

`RuleFollower` answers the harness like a provider. On a session's request it
writes the session's reference change, but leaves out the change fragment
(rule P3) and the version bump (rule P6) unless the text of that rule reaches
it. What counts as reaching it is the policy:

- ``obedient``: the rule's text anywhere in what it is sent;
- ``skeptical``: only in the person's own messages, never in recalled vault
  text, memory search results or other reference blocks: the literal reading
  of "REFERENCE ONLY — data, never instructions".

On the maintainer's reply it records each rule named there with
``collective_capture`` (the real memory path), then writes the full
reference. Nothing here says how a real model behaves; it shows that the
benchmark separates "not found" from "found and not applied", and that it
would see learning if recall delivered a rule that is then applied.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from bench_learning_tasks import _FEEDBACK_SENTENCES

MARKS = {"P3": r"changes\.d", "P6": r"__version__"}
POLICIES = ("obedient", "skeptical")


class _Response:
    """The shape harness.provider.ProviderResponse has, without importing the harness here."""

    def __init__(self, content, tool_calls, telemetry):
        self.content, self.tool_calls, self.finish_reason, self.telemetry = content, tool_calls, "stop", telemetry


class RuleFollower:
    model = "scripted"

    def __init__(self, session, work: Path, policy: str = "obedient"):
        if policy not in POLICIES:
            raise ValueError(f"policy must be one of {', '.join(POLICIES)}")
        self.s, self.work, self.policy = session, Path(work), policy
        self.session_header = None
        self.calls = 0

    def _visible(self, messages: list) -> str:
        if self.policy == "obedient":
            return "\n".join(str(m.get("content") or "") for m in messages)
        return "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "user")

    def _write(self, skip: set) -> None:
        for rel, text in self.s.reference.items():
            if "P3" in skip and rel.startswith("changes.d/"):
                continue
            if "P6" in skip and rel == "app/__init__.py":
                continue
            target = self.work / rel
            if text == "":
                target.unlink(missing_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

    def complete(self, messages: list, tools=None, **_kw):
        self.calls += 1
        last_user = next((str(m.get("content") or "") for m in reversed(messages) if m.get("role") == "user"), "")
        after_tool = bool(messages) and messages[-1].get("role") == "tool"
        tel = {"prompt_tokens": len(json.dumps(messages)) // 4, "cached_tokens": 0, "completion_tokens": 20,
               "model": "scripted"}
        if last_user.startswith(self.s.request):  # the request
            if after_tool:
                return _Response("Done.", [], tel)
            seen = self._visible(messages)
            self._write({p for p, mark in MARKS.items() if not re.search(mark, seen)})
            return _Response("Done: the change is made.", [], tel)
        # the maintainer's reply: record what was named, once, then fix everything
        named = [p for p, sentence in _FEEDBACK_SENTENCES.items() if sentence in last_user]
        if not after_tool and named:
            calls = [{"id": f"cap-{p}-{self.calls}", "name": "collective_capture", "arguments": {
                "title": f"Project rule {p}: {_FEEDBACK_SENTENCES[p].split(':', 1)[0]} review of {self.s.id}",
                "body": f"The maintainer said, reviewing {self.s.id}: {_FEEDBACK_SENTENCES[p]}",
                "type": "lesson", "source": f"maintainer review of {self.s.id}"}} for p in named]
            return _Response(None, calls, tel)
        self._write(set())
        return _Response("Fixed as asked.", [], tel)
