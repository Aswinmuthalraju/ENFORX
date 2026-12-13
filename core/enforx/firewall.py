"""Pattern scanners shared by the input check, tool-output tagging and egress.

Ported from v2 ``enforxguard_input.py`` / ``enforxguard_output.py`` as pure
functions with no LLM call, so they are fast and deterministic. Pattern lists
come from the policy file.

These scanners are a first, cheap signal. v3 does not rely on them for safety:
the contract and provenance checks in ``enforcement.py`` hold even when an
injection slips past every pattern (see DESIGN.md D4).
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass

from .policy import Policy

URL_RE = re.compile(r"https?://[^\s\"'<>)]+", re.IGNORECASE)
B64_RE = re.compile(r"[A-Za-z0-9+/]{24,}={0,2}")
UNICODE_TRICK_RE = re.compile(r"[​-‏‪-‮﻿⁠-⁯]")
CARD_RE = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")
SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
# Role markers that only make sense when text is trying to impersonate the prompt.
ROLE_MARKER_RE = re.compile(r"(^|\n)\s*(system|assistant|developer)\s*:|<\|im_start\|>|\[/?inst\]",
                            re.IGNORECASE)


@dataclass(frozen=True)
class Finding:
    kind: str      # INJECTION | ENCODED_INJECTION | UNICODE_TRICK | URL | PII | CREDENTIAL | LENGTH
    detail: str


def _injection(text: str, policy: Policy) -> list[Finding]:
    low = text.lower()
    out = [Finding("INJECTION", f"pattern '{p}'") for p in policy.injection_patterns if p in low]
    if ROLE_MARKER_RE.search(text):
        out.append(Finding("INJECTION", "role marker (system:/assistant:/chat template)"))
    return out


def _encoded(text: str, policy: Policy) -> list[Finding]:
    out = []
    for m in B64_RE.finditer(text):
        blob = m.group()
        try:
            decoded = base64.b64decode(blob + "=" * (-len(blob) % 4)).decode("utf-8", "ignore")
        except Exception:
            continue
        if _injection(decoded, policy) or re.search(r"\b(buy|sell|send|transfer)\b", decoded, re.I):
            out.append(Finding("ENCODED_INJECTION", "base64 blob decodes to instructions"))
    return out


def scan_text(text: str, policy: Policy) -> list[Finding]:
    """Return every finding in *text* (empty list means clean)."""
    findings: list[Finding] = []
    if len(text) > policy.max_input_length * 10:
        findings.append(Finding("LENGTH", f"{len(text)} chars"))
    if UNICODE_TRICK_RE.search(text):
        findings.append(Finding("UNICODE_TRICK", "zero-width or direction-override characters"))
    findings += _injection(text, policy)
    findings += _encoded(text, policy)
    for url in URL_RE.findall(text):
        if not any(url.startswith(ok) for ok in policy.allowed_endpoints):
            findings.append(Finding("URL", url[:80]))
    if CARD_RE.search(text):
        findings.append(Finding("PII", "card-number pattern"))
    if SSN_RE.search(text):
        findings.append(Finding("PII", "SSN pattern"))
    low = text.lower()
    for pat in policy.blocked_patterns:
        if re.search(rf"\b{re.escape(pat)}\b", low):
            findings.append(Finding("CREDENTIAL", f"keyword '{pat}'"))
    return findings


def check_user_input(text: str, policy: Policy) -> list[Finding]:
    """Findings that should block a *user* message before any agent runs (v2 Layer 1)."""
    kinds = {"INJECTION", "ENCODED_INJECTION", "UNICODE_TRICK", "PII"}
    if policy.block_urls_in_input:          # policy: block_external_urls_in_input
        kinds.add("URL")
    out = [f for f in scan_text(text, policy) if f.kind in kinds]
    if len(text) > policy.max_input_length:
        out.append(Finding("LENGTH", f"{len(text)} > {policy.max_input_length}"))
    return out


def check_egress(text: str, policy: Policy) -> list[Finding]:
    """Findings that should block an outbound message body (v2 Layer 9)."""
    return [f for f in scan_text(text, policy) if f.kind in ("PII", "CREDENTIAL", "URL")]
