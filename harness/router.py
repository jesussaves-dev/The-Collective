"""Pure Borg drone routing policy — Python port of baseline ``router.ts``.

Zero I/O, PURE (except ``note_writer_model``, which mutates the caller's
``wrote`` set exactly as the baseline does). Ported atomically as one unit
from ``~/collective/omp-extension/borg/router.ts`` (524 lines,
tag ``borg-v1.0.0-qualified``); semantics preserved including quirks:
``bare()`` strips only ``:[a-z]+$``; the push approval rule has NO
``--dry-run`` exemption (``git push --dry-run`` is flagged, per G3.2);
quota-percent notes use JS ``Math.round`` (half-up), not Python banker's
rounding. Standalone profiles are OpenCode-Go-only: callers pass
``policy="strict-go"`` (or preset ``"opencode-go"``); the hybrid premium
paths remain inert unless a non-strict policy is explicitly configured.

Invariants (baseline header): never route to training-enabled models;
strict-go fail-closed on Go models only; Sentinel in Go mode = ZDR only;
auditor prefers a vendor family independent of every writer; destructive
actions require human approval.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Optional

GO_PREFIX = "opencode-go/"

MODELS = {
    "HY4_FLASH": "opencode-go/hy4-flash",
    "DEEPSEEK_FLASH": "opencode-go/deepseek-v4.1-flash",
    "MUSE_EMBER": "opencode-go/muse-ember-1.1",
    "SUBQ_SAVANT": "opencode-go/subq-savant-1.5",
    "KIMI_FLASH": "opencode-go/kimi-k3.2-flash",
    "DEEPSEEK_PRO": "opencode-go/deepseek-v4-pro",
    "MINIMAX_M4": "opencode-go/minimax-m4",
    "CLAUDE_SONNET": "anthropic/claude-sonnet-5-6",
    "CLAUDE_OPUS": "anthropic/claude-opus-5-6",
}

TRAINING_MODELS = frozenset({
    "opencode-go/beam-contributor",
    "opencode-go/iceman-contributor-free",
})

ZDR_MODELS = frozenset({
    MODELS["HY4_FLASH"],
    MODELS["DEEPSEEK_FLASH"],
    MODELS["KIMI_FLASH"],
    MODELS["DEEPSEEK_PRO"],
    MODELS["MINIMAX_M4"],
    "opencode-go/glm-5.3-flash",
    "opencode-go/glm-5.4",
    "opencode-go/mimo-v2.6-flash",
    "opencode-go/qwen3.8-flash",
    "opencode-go/qwen4-max",
    "opencode-go/step-5",
})

AGENT_TO_ROLE = {
    "scout": "gatherer",
    "gatherer": "gatherer",
    "sonic": "mechanic",
    "mechanic": "mechanic",
    "analyst": "analyst",
    "task": "builder",
    "builder": "builder",
    "reviewer": "auditor",
    "auditor": "auditor",
    "security-reviewer": "sentinel",
    "sentinel": "sentinel",
    "second-opinion": "queen",
    "queen": "queen",
}

WRITER_ROLES = {
    "gatherer": False,
    "mechanic": True,
    "analyst": False,
    "builder": True,
    "auditor": False,
    "sentinel": False,
    "queen": False,
}

CONSERVE_AT = 0.80
FULL_AT = 0.98
DEFAULT_MAX_CONCURRENCY = 3
HOST_MAX_CONCURRENCY = 4
DEFAULT_MAX_DISPATCHES = 12
DEFAULT_MAX_FAILURES = 4
DEFAULT_MAX_WAVES = 6

_HF = MODELS["HY4_FLASH"]
_DF = MODELS["DEEPSEEK_FLASH"]
_ME = MODELS["MUSE_EMBER"]
_SS = MODELS["SUBQ_SAVANT"]
_KF = MODELS["KIMI_FLASH"]
_DP = MODELS["DEEPSEEK_PRO"]
_MM = MODELS["MINIMAX_M4"]

NORMAL_GO_ROUTES = {
    "gatherer": [f"{_HF}:low", f"{_DF}:low", f"{_ME}:low", f"{_SS}:low"],
    "mechanic": [f"{_ME}:low", f"{_HF}:low", f"{_DF}:low"],
    "analyst": [f"{_DF}:high", f"{_SS}:medium", f"{_KF}:high", f"{_HF}:high"],
    "builder": [f"{_ME}:high", f"{_DF}:high", f"{_MM}:high", f"{_HF}:high", f"{_SS}:high"],
    "auditor": [f"{_KF}:high", f"{_DP}:high", f"{_HF}:high", f"{_ME}:high", f"{_DF}:high"],
    "sentinel": [f"{_KF}:high", f"{_DP}:high", f"{_MM}:high", f"{_DF}:high", f"{_HF}:high"],
    "queen": [f"{_KF}:high", f"{_DP}:high", f"{_MM}:high", f"{_SS}:high", f"{_HF}:high"],
}

CONSERVE_GO_ROUTES = {
    "gatherer": [f"{_HF}:low", f"{_DF}:low", f"{_ME}:low"],
    "mechanic": [f"{_HF}:low", f"{_ME}:low", f"{_DF}:low"],
    "analyst": [f"{_DF}:high", f"{_HF}:high", f"{_ME}:medium"],
    "builder": [f"{_HF}:high", f"{_DF}:high", f"{_ME}:medium"],
    "auditor": [f"{_HF}:high", f"{_DF}:high", f"{_ME}:high"],
    "sentinel": [f"{_DF}:high", f"{_HF}:high", f"{_KF}:high"],
    "queen": [f"{_DF}:high", f"{_HF}:high", f"{_SS}:high"],
}

TRAINING_MODEL_IDS = frozenset({"beam-contributor", "iceman-contributor-free"})


@dataclass
class RouterState:
    policy: str = "go-first"
    dispatches_used: int = 0
    max_dispatches: int = DEFAULT_MAX_DISPATCHES
    failures: int = 0
    max_failures: int = DEFAULT_MAX_FAILURES
    used: Optional[float] = None
    cooling: set = field(default_factory=set)
    wrote: set = field(default_factory=set)
    lead: Optional[str] = None
    preset: Optional[str] = None
    escalate: bool = False


@dataclass
class RouteDecision:
    role: str
    model: list
    note: str
    mode: str
    blocked: Optional[str] = None


@dataclass
class ApprovalGate:
    requires_approval: bool
    reasons: list = field(default_factory=list)


@dataclass
class WaveValidation:
    ok: bool
    errors: list = field(default_factory=list)


def bare(selector: str) -> str:
    return re.sub(r":[a-z]+$", "", selector)


def family_of(selector: str) -> str:
    full = bare(selector)
    if full.startswith("anthropic/"):
        return "anthropic"
    if full.startswith("openai-codex/") or full.startswith("openai/"):
        return "openai"
    if full.startswith("antigravity-cli/") or full.startswith("google/"):
        return "anthropic" if "claude" in full else "google-gemini"
    ident = full[len(GO_PREFIX):] if full.startswith(GO_PREFIX) else full
    if ident.startswith("muse-"):
        return "meta-muse"
    if ident.startswith("deepseek-"):
        return "deepseek"
    if ident.startswith("hy4"):
        return "tencent-hy"
    if ident.startswith("kimi-"):
        return "moonshot-kimi"
    if ident.startswith("subq-"):
        return "subquadratic"
    if ident.startswith("minimax-"):
        return "minimax"
    if ident.startswith("glm-"):
        return "zhipu-glm"
    if ident.startswith("qwen"):
        return "alibaba-qwen"
    if ident.startswith("mimo-"):
        return "xiaomi-mimo"
    if ident.startswith("step-"):
        return "stepfun"
    if ident.startswith("longcat-"):
        return "meituan-longcat"
    return ident


def _model_id_part(selector: str) -> str:
    b = bare(selector).strip().lower()
    slash = b.find("/")
    return b[slash + 1:] if slash >= 0 else b


def is_training_model(selector: str) -> bool:
    b = bare(selector).strip().lower()
    return b in TRAINING_MODELS or _model_id_part(b) in TRAINING_MODEL_IDS


def _is_unsafe_pattern(selector: str) -> bool:
    s = selector.strip()
    if not s:
        return True
    if "*" in s or "?" in s:
        return True
    if "/" not in s and not s.startswith("<"):
        return True
    return False


def is_safe_go_model(selector: str) -> bool:
    if _is_unsafe_pattern(selector):
        return False
    ident = bare(selector)
    return ident.startswith(GO_PREFIX) and not is_training_model(ident)


def is_zdr_go_model(selector: str) -> bool:
    return bare(selector) in ZDR_MODELS


def quota_mode(used: Optional[float] = None) -> str:
    if used is None:
        return "normal"
    if used >= FULL_AT:
        return "limit"
    if used >= CONSERVE_AT:
        return "conserve"
    return "normal"


def resolve_role(agent: str) -> str:
    return AGENT_TO_ROLE.get(agent, "builder")


def effective_policy(policy: str, preset: Optional[str] = None) -> str:
    if preset == "opencode-go":
        return "strict-go"
    return policy


def _pct(used: float) -> int:
    # JS Math.round is half-up; Python round() is banker's — do not use it.
    return int(math.floor(used * 100 + 0.5))


def _dedupe_models(models, strict_go: bool) -> list:
    seen = set()
    out = []
    for m in models:
        if not m or _is_unsafe_pattern(m) or is_training_model(m):
            continue
        if strict_go and not is_safe_go_model(m):
            continue
        if m in seen:
            continue
        seen.add(m)
        out.append(m)
    return out


def route_drone(agent: str, configured, state: RouterState) -> RouteDecision:
    role = resolve_role(agent)
    mode = quota_mode(state.used)
    policy = effective_policy(state.policy, state.preset)
    strict_go = policy == "strict-go"

    if state.dispatches_used >= state.max_dispatches:
        return RouteDecision(
            role=role, model=[], mode=mode,
            note=f"dispatch budget reached ({state.dispatches_used}/{state.max_dispatches})",
            blocked=f"Swarm dispatch budget exhausted ({state.dispatches_used}/{state.max_dispatches}). "
                    "Run /drones recover or /drones stop.")
    if state.failures >= state.max_failures:
        return RouteDecision(
            role=role, model=[], mode=mode,
            note=f"failure circuit breaker open ({state.failures}/{state.max_failures})",
            blocked=f"Swarm circuit breaker tripped after {state.failures} failures. "
                    "Inspect failures before resuming.")

    safe_configured = [
        m for m in configured
        if not _is_unsafe_pattern(m) and not is_training_model(m)
        and (not strict_go or is_safe_go_model(m))
    ]
    why: list = []
    if mode == "limit":
        why.append(f"Go {_pct(state.used if state.used is not None else 1)}% used")
    elif mode == "conserve":
        why.append(f"Go {_pct(state.used if state.used is not None else 0)}% conserve")
    elif state.used is None:
        why.append("Go quota unknown")

    sentinel_configured = [
        m for m in safe_configured
        if not bare(m).startswith(GO_PREFIX) or is_zdr_go_model(m)
    ]

    if role == "sentinel" and not strict_go and policy == "hybrid":
        prem = sentinel_configured if sentinel_configured else [f"{MODELS['CLAUDE_SONNET']}:high"]
        go_zdr = [m for m in NORMAL_GO_ROUTES["sentinel"]
                  if bare(m) not in state.cooling and is_zdr_go_model(m)]
        return RouteDecision(role=role, model=_dedupe_models([*prem, *go_zdr], False),
                             mode=mode, note="sentinel hybrid ZDR/premium")

    if role == "queen" and not strict_go and (policy == "hybrid" or state.escalate):
        lead_fam = family_of(state.lead) if state.lead else None
        table = NORMAL_GO_ROUTES if mode == "normal" else CONSERVE_GO_ROUTES
        go_pool = [m for m in table["queen"] if bare(m) not in state.cooling]
        combined = [*safe_configured, f"{MODELS['CLAUDE_OPUS']}:high", *go_pool]
        distinct = [m for m in combined if family_of(m) != lead_fam] if lead_fam else combined
        return RouteDecision(
            role=role,
            model=_dedupe_models([*distinct, *combined] if distinct else combined, False),
            mode=mode,
            note=f"escalation distinct from {lead_fam}" if lead_fam else "escalation")

    if mode == "limit" and not strict_go and safe_configured:
        if role == "sentinel":
            limit_pool = [m for m in safe_configured
                          if not bare(m).startswith(GO_PREFIX) or is_zdr_go_model(m)]
        else:
            limit_pool = safe_configured
        if limit_pool:
            return RouteDecision(
                role=role, model=_dedupe_models(limit_pool, False), mode=mode,
                note=f"Go {_pct(state.used if state.used is not None else 1)}% used: preset fallback")

    table = NORMAL_GO_ROUTES if mode == "normal" else CONSERVE_GO_ROUTES
    base = table[role]
    ready = [m for m in base if bare(m) not in state.cooling]
    if not ready:
        ready = list(base)
        why.append("all Go candidates cooling")
    elif len(ready) < len(base):
        why.append("skipping failed model")

    fallback_tail = [] if strict_go else safe_configured

    if role == "auditor":
        wrote_families = {family_of(m) for m in state.wrote}
        diff_family = [m for m in ready
                       if bare(m) not in state.wrote and family_of(m) not in wrote_families]
        diff_model = [m for m in ready if bare(m) not in state.wrote]
        chosen = diff_family if diff_family else (diff_model if diff_model else ready)
        if diff_family:
            why.append("independent family from writer")
        elif diff_model:
            why.append("independent model from writer")
        return RouteDecision(role=role,
                             model=_dedupe_models([*chosen, *ready, *fallback_tail], strict_go),
                             mode=mode, note=", ".join(why) or "Go auditor")

    if role == "sentinel":
        zdr = [m for m in ready if is_zdr_go_model(m)]
        pool = zdr if zdr else ready
        wrote_families = {family_of(m) for m in state.wrote}
        independent = [m for m in pool
                       if bare(m) not in state.wrote and family_of(m) not in wrote_families]
        chosen = [*independent, *pool] if independent else pool
        sentinel_fallback = [] if strict_go else sentinel_configured
        why.append("ZDR + independent" if independent else "ZDR")
        return RouteDecision(role=role,
                             model=_dedupe_models([*chosen, *sentinel_fallback], strict_go),
                             mode=mode, note=", ".join(why))

    if role == "queen":
        lead_fam = family_of(state.lead) if state.lead else None
        distinct = [m for m in ready if family_of(m) != lead_fam] if lead_fam else ready
        if lead_fam and distinct:
            why.append(f"distinct from lead ({lead_fam})")
        return RouteDecision(
            role=role,
            model=_dedupe_models([*(distinct if distinct else ready), *ready, *fallback_tail],
                                 strict_go),
            mode=mode, note=", ".join(why) or "Go escalation")

    return RouteDecision(role=role,
                         model=_dedupe_models([*ready, *fallback_tail], strict_go),
                         mode=mode, note=", ".join(why) or f"Go {role}")


def note_writer_model(agent: str, model: Optional[str], wrote: set) -> None:
    if not model or is_training_model(model):
        return
    if WRITER_ROLES[resolve_role(agent)]:
        wrote.add(bare(model))


# ---------- Human-approval gate detector (baseline patterns verbatim) ----------

GIT_PREFIX = (r"\bgit(?:\s+(?:-[Cc]\s+\S+|--git-dir(?:=\S+|\s+\S+)"
              r"|--work-tree(?:=\S+|\s+\S+)|--no-pager))*")

APPROVAL_RULES = [
    (re.compile(GIT_PREFIX + r"\s+push\b", re.I), "remote git push"),
    (re.compile(GIT_PREFIX + r"\s+merge\b|\bmerge\s+(?:pr|branch|to\s+main|into\s+main)\b", re.I),
     "branch merge"),
    (re.compile(GIT_PREFIX + r"\s+(?:reset\s+--hard\b|checkout\s+--(?=\s|$|ours\b|theirs\b|pathspec-from-file\b)|clean\s+-[a-z]*f|"
                r"branch\s+-D\b|stash\s+(?:drop|clear)\b|restore\b)", re.I),
     "destructive git reset/clean/discard"),
    (re.compile(r"\bforce[- ]push\b|(?<!\S)--force(?:-with-lease)?(?!\S)|(?<!\S)-f(?!\S)(?=.*\bpush\b)", re.I),
     "force push / history rewrite"),
    (re.compile(r"\bgh\s+(?:pr|issue|release)\s+(?:create|merge|close|comment|delete|upload|edit)\b|\bpublish\b|\bdeploy\b|\brelease\b", re.I),
     "remote publication / deployment"),
    (re.compile(r"\brm\b[^;|&]*(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|(?<!\S)-r(?!\S)[^;|&]*(?<!\S)-f(?!\S)|(?<!\S)-f(?!\S)[^;|&]*(?<!\S)-r(?!\S))|\bshred\b|\bwipefs\b|\bmkfs\b", re.I),
     "destructive file/disk removal"),
    (re.compile(r"\bsudo\b|\bdd\b[^;|&]*\b(?:if|of)=|\bflash(?:ing)?\b|(?:(?<!\S)|-[a-zA-Z]+)/dev/(?:sd|nvme|mmcblk|vd|hd|loop|disk)", re.I),
     "privileged or block-device write"),
    (re.compile(r"\bdelete\s+(?:branch|vault|backup|repo)\b|\bdrop\s+(?:table|database)\b", re.I),
     "destructive delete/drop"),
]


# Disambiguate only a read verb's immediate noun object. Keep the rest
# of the request subject to every rule, including later release actions.
_READ_RELEASE = re.compile(
    r"^(?:please +)?(?:read|review|summari[sz]e|inspect|explain|check|list|"
    r"search(?: +the +vault +for)?) +(?:the +)?(?:upstream +)?"
    r"release +(?:notes|metadata|history)\b"
    r"(?: +at +https://[\w.-]+/release-notes/[\w./-]+)?", re.I)


_EXPLICIT_REMOTE_ACTION = re.compile(
    r"\bgh\s+(?:pr|issue|release)\s+(?:create|merge|close|comment|delete|upload|edit)\b"
    r"|\bpublish\b|\bdeploy\b"
    r"|\b(?:cut|create|ship|push|tag|draft|delete|remove|upload|edit)\s+"
    r"(?:(?:a|the|new|this|that|our|next|final)\s+)*release\b",
    re.I,
)
_READ_ONLY_SUBAGENTS = frozenset({
    "scout", "security-reviewer", "second-opinion", "reviewer", "analyst",
})
_READ_ONLY_ROLES = frozenset({
    "gatherer", "analyst", "auditor", "sentinel", "queen",
})
_LOCAL_BRAIN_SUBCOMMANDS = frozenset({
    "remember", "capture", "checkpoint", "triage", "search", "resume", "context",
    "show", "list", "doctor", "metrics", "index", "graph-index", "graph",
    "unimatrix", "version", "feedback", "update",
})
_SAFE_READ_ONLY_CMDS = frozenset({
    "cat", "head", "tail", "nl", "wc", "stat", "file", "ls", "rg", "grep", "jq",
    "cut", "sort", "uniq", "diff", "cmp", "readlink", "realpath", "sha256sum",
    "md5sum", "b2sum",
})
_SAFE_GIT_READ_SUBCMDS = frozenset({
    "status", "diff", "log", "show", "rev-parse", "rev-list", "describe",
    "ls-files", "ls-tree", "blame", "cat-file", "merge-base", "shortlog",
    "grep",
})


def parse_simple_shell_command(raw: str) -> Optional[list]:
    """Strictly parse a single simple shell command with zero chaining/redirection."""
    s = (raw or "").strip()
    if not s or "\n" in s or "\r" in s:
        return None
    argv: list = []
    cur = []
    in_token = False
    quote: Optional[str] = None
    i = 0
    while i < len(s):
        ch = s[i]
        if quote == "'":
            if ch == "'":
                quote = None
            else:
                cur.append(ch)
            i += 1
            continue
        if quote == '"':
            if ch == "`" or (ch == "$" and i + 1 < len(s) and s[i + 1] in "({"):
                return None
            if ch == "\\":
                if i + 1 >= len(s):
                    return None
                cur.append(s[i + 1])
                i += 2
                continue
            if ch == '"':
                quote = None
            else:
                cur.append(ch)
            i += 1
            continue
        # Reject chaining, redirection, substitution, ANSI-C quoting ($'...'),
        # variable expansion, brace expansion, and subshell metacharacters.
        if ch in ";|&<>()`${}":
            return None
        if ch in ("'", '"'):
            quote = ch
            in_token = True
            i += 1
            continue
        if ch == "\\":
            if i + 1 >= len(s):
                return None
            cur.append(s[i + 1])
            in_token = True
            i += 2
            continue
        if ch.isspace():
            if in_token:
                argv.append("".join(cur))
                cur = []
                in_token = False
            i += 1
            continue
        cur.append(ch)
        in_token = True
        i += 1
    if quote is not None:
        return None
    if in_token:
        argv.append("".join(cur))
    return argv if argv else None


def _cmd_base(token: str) -> str:
    return token.rsplit("/", 1)[-1]


_BLOCK_DEV_ARG = re.compile(r"/dev/(?:sd|nvme|mmcblk|vd|hd|loop|disk)", re.I)


def _is_local_brain_cmd(argv: list) -> bool:
    idx = 0
    # Allow only BRAIN_* env vars (never PATH, LD_PRELOAD, PYTHONPATH, etc.).
    while idx < len(argv) and re.match(r"^BRAIN_[A-Z0-9_]*=", argv[idx]):
        idx += 1
    if idx >= len(argv):
        return False
    bin_name = _cmd_base(argv[idx])
    sub_idx = idx + 1
    if bin_name in ("python", "python3"):
        if sub_idx >= len(argv):
            return False
        script = argv[sub_idx]
        norm = script.replace("\\", "/")
        if (
            script.startswith("-")
            or ".." in norm
            or not (norm == "brain/brain.py" or norm.endswith("/brain/brain.py"))
        ):
            return False
        sub_idx += 1
    elif bin_name != "brain":
        return False
    while sub_idx < len(argv) and argv[sub_idx].startswith("--"):
        flag = argv[sub_idx]
        if flag in ("--root", "--vault", "--db"):
            sub_idx += 2
        elif flag.startswith(("--root=", "--vault=", "--db=")):
            sub_idx += 1
        else:
            break
    return sub_idx < len(argv) and argv[sub_idx] in _LOCAL_BRAIN_SUBCOMMANDS


def _has_dangerous_git_sub_flag(args: list) -> bool:
    for a in args:
        if a == "--":
            break
        if (
            a == "-O"
            or re.match(r"^-O.+", a)
            or a == "--open-files-in-pager"
            or a.startswith("--open-files-in-pager=")
            or a == "--output"
            or a.startswith("--output=")
            or a == "--ext-diff"
            or a == "--exec"
            or a.startswith("--exec=")
        ):
            return True
    return False


def _is_safe_read_only_git(argv: list) -> bool:
    if _cmd_base(argv[0]) != "git":
        return False
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok in ("-C", "--git-dir", "--work-tree"):
            i += 2
            continue
        if tok == "--no-pager" or tok.startswith(("--git-dir=", "--work-tree=")):
            i += 1
            continue
        if tok.startswith("-"):
            return False
        break
    if i >= len(argv):
        return False
    sub = argv[i]
    rest = argv[i + 1:]
    if _has_dangerous_git_sub_flag(rest):
        return False
    if sub in _SAFE_GIT_READ_SUBCMDS:
        return True
    if sub == "reflog":
        first_pos = next((a for a in rest if not a.startswith("-")), None)
        if first_pos is not None and first_pos != "show":
            return False
        if any(a in ("expire", "delete") or a.startswith("--expire") for a in rest):
            return False
        return True
    if sub in ("branch", "tag"):
        has_mutating = any(
            re.match(r"^-(?:[dDfFmMcCas]|.*(?:d|D|f|F|m|M))", a)
            or a in ("--delete", "--force", "--move", "--copy")
            for a in rest
        )
        has_list = not rest or any(
            a in ("--list", "-l", "-a", "--all", "-r", "--remotes") for a in rest
        )
        return not has_mutating and has_list
    return False


def _has_dangerous_read_only_cmd_flag(bin_name: str, args: list) -> bool:
    for a in args:
        if a == "--":
            break
        if (
            a == "--pre"
            or a.startswith("--pre=")
            or a == "--pre-glob"
            or a.startswith("--pre-glob=")
            or a == "--hostname-bin"
            or a.startswith("--hostname-bin=")
            or a == "--compress-program"
            or a.startswith("--compress-program=")
            or a == "--output"
            or a.startswith("--output=")
            or a == "-O"
            or a == "--open-files-in-pager"
            or a.startswith("--open-files-in-pager=")
            or a == "--ext-diff"
        ):
            return True
        if bin_name == "sort":
            if (
                a == "-o"
                or a.startswith("-o")
                or a == "-T"
                or a.startswith("-T")
                or a == "--temporary-directory"
                or a.startswith("--temporary-directory=")
                or (re.match(r"^-[a-zA-Z]+$", a) and ("o" in a or "T" in a))
            ):
                return True
    return False


def _is_safe_read_only_command(argv: list) -> bool:
    if any(_BLOCK_DEV_ARG.search(a) for a in argv):
        return False
    if _is_local_brain_cmd(argv) or _is_safe_read_only_git(argv):
        return True
    bin_name = _cmd_base(argv[0])
    if bin_name not in _SAFE_READ_ONLY_CMDS:
        return False
    if _has_dangerous_read_only_cmd_flag(bin_name, argv[1:]):
        return False
    return True


def check_approval_gate(
    text: str,
    *,
    kind: Optional[str] = None,
    tool_name: Optional[str] = None,
    agent: Optional[str] = None,
    role: Optional[str] = None,
) -> ApprovalGate:
    _ = tool_name
    text = text or ""
    if kind == "command":
        argv = parse_simple_shell_command(text)
        if argv and _is_safe_read_only_command(argv):
            return ApprovalGate(requires_approval=False, reasons=[])

    reasons = [label for pattern, label in APPROVAL_RULES if pattern.search(text)]
    if not reasons:
        return ApprovalGate(requires_approval=False, reasons=[])

    if (kind != "eval" and reasons == ["remote publication / deployment"]
            and not re.search(r"[;|&$`<>\\\n\r]", text)):
        match = _READ_RELEASE.match(text)
        if match:
            rest = text[match.end():]
            if not any(pattern.search(rest) for pattern, _ in APPROVAL_RULES):
                reasons = []

    if kind == "subagent" and reasons == ["remote publication / deployment"]:
        is_ro = (
            (agent is not None and agent.lower() in _READ_ONLY_SUBAGENTS)
            or (role is not None and role in _READ_ONLY_ROLES)
        )
        if is_ro and not _EXPLICIT_REMOTE_ACTION.search(text):
            reasons = []

    return ApprovalGate(requires_approval=bool(reasons), reasons=reasons)


# ---------- Wave file-ownership & heavy-job validator ----------

def _paths_overlap(a: str, b: str) -> bool:
    na = re.sub(r"/+$", "", a.strip().removeprefix("./"))
    nb = re.sub(r"/+$", "", b.strip().removeprefix("./"))
    if not na or not nb:
        return False
    return na == nb or na.startswith(nb + "/") or nb.startswith(na + "/")


def _task_get(task, key, default=None):
    if isinstance(task, dict):
        return task.get(key, default)
    return getattr(task, key, default)


def validate_wave(tasks, max_concurrency=DEFAULT_MAX_CONCURRENCY) -> WaveValidation:
    errors: list = []
    try:
        cap = max(1, min(HOST_MAX_CONCURRENCY, max_concurrency))
    except TypeError:
        cap = DEFAULT_MAX_CONCURRENCY
    tasks = list(tasks)
    if len(tasks) > cap:
        errors.append(
            f"wave has {len(tasks)} parallel tasks, exceeding maxConcurrency={cap}")
    heavy = [t for t in tasks if _task_get(t, "heavy")]
    if len(heavy) > 1:
        errors.append(
            f"wave has {len(heavy)} heavy jobs "
            f"({', '.join(str(_task_get(t, 'id')) for t in heavy)}); max 1 heavy job per wave")
    writers = [t for t in tasks
               if WRITER_ROLES.get(_task_get(t, "role") or "", False)
               and _task_get(t, "files")]
    for i in range(len(writers)):
        for j in range(i + 1, len(writers)):
            for fa in _task_get(writers[i], "files") or []:
                for fb in _task_get(writers[j], "files") or []:
                    if _paths_overlap(fa, fb):
                        errors.append(
                            f"overlapping write ownership in same wave: "
                            f"{_task_get(writers[i], 'id')} ({fa}) vs "
                            f"{_task_get(writers[j], 'id')} ({fb})")
    return WaveValidation(ok=not errors, errors=errors)


def clamp_concurrency(n) -> int:
    if isinstance(n, bool) or not isinstance(n, (int, float)):
        return DEFAULT_MAX_CONCURRENCY
    if isinstance(n, float) and not math.isfinite(n):
        return DEFAULT_MAX_CONCURRENCY
    return max(1, min(HOST_MAX_CONCURRENCY, math.floor(n)))
