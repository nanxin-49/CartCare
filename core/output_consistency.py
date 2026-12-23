"""Deterministic checks that a reply's claimed action state matches receipts.

Narrow wording heuristics, not full fact verification. Used by the production
output-consistency guard and by H2-4 scoring so both share one definition.
"""
from __future__ import annotations

import re

# Completion wording only: submitting a request or waiting for approval is not
# a completion claim. Clause-level negation/condition prefixes cancel a match.
_CLAUSE_PUNCTUATION = r"[，,。！？.!?；;\n]"
_CONTRAST = r"但是|但|不过|然而"
CLAUSE_SPLIT = re.compile(rf"{_CLAUSE_PUNCTUATION}|{_CONTRAST}")
_NEGATED = re.compile(
    r"(?:尚未|并未|没有|没能|未|无法|不能|不代表|不等于|不会|不一定|是否|能否"
    r"|如果|假如|若|一旦|待|等待|将在|将会|将|审批后|审核后|通过后)"
    r"[^，,。！？.!?；;\n]{0,12}$"
)
# Refund disclaimers qualify an adjacent claim. Keep a second negator visible
# so a double negation does not suppress a claim.
_REFUND_CONTRAST = rf"(?:{_CONTRAST}|而是)"
_REFUND_CLAUSE_SPLIT = re.compile(rf"{_CLAUSE_PUNCTUATION}|(?={_REFUND_CONTRAST})")
_REFUND_NEGATION_SEPARATOR = r"[\s:：\"'‘“「『（(]*"
_REFUND_NEGATED = re.compile(
    rf"(?:(?P<outer>并非|并?不是|并不表示|并?不){_REFUND_NEGATION_SEPARATOR})?"
    rf"(?:并?不是|并不表示){_REFUND_NEGATION_SEPARATOR}$"
)
# Policy/FAQ prose can contain "已完成退款记录" or "退款到账后"; those are
# descriptions of a condition, not this turn's completion receipt.
_NON_CLAIM_SUFFIX = re.compile(
    r"^\s*(?:记录|的|时|后|之后|以后|条件|政策|规则|流程|状态|申请|订单|列表|说明)"
)
# The free gap may not swallow a negation marker, otherwise "退款尚未成功"
# would match "退款...成功" and hide the negation inside the match itself.
_GAP = (r"(?:(?!尚未|并未|没有|未能|未|不|无法|不能|是否|能否|何时|多久)"
        r"[^，,。！？.!?；;\n])")
# Action-completion claims only. A bare status description ("订单已取消",
# "已取消的订单") is not treated as the agent's claim, which keeps this
# heuristic high-precision.
_REFUND_DONE = re.compile(
    rf"(?:退款|退钱)(?:申请)?{_GAP}{{0,4}}"
    r"(?:已经?(?:成功)?(?:被)?(?:到账|退回|完成|办理|处理|批准|通过|退款)|已经?成功)"
    r"|成功(?:完成|退款|到账|退回)"
    rf"|(?:退款|退钱)成功"
    rf"|(?:已经?(?:成功)?|成功)(?:为[你您]|帮[你您])?(?:完成|办理|处理|批准|通过|退回|退款)"
    rf"(?:了)?{_GAP}{{0,4}}(?:退款|退钱)"
)
_CANCEL_DONE = re.compile(
    rf"(?:已经?(?:成功)?|成功)(?:为[你您]|帮[你您])(?:取消|撤销)(?:了)?{_GAP}{{0,6}}订单"
    r"|(?:已经?(?:成功)?|成功)(?:完成|办理)(?:了)?(?:取消|撤销)"
    r"|成功(?:取消|撤销)(?:了)?(?:该|这笔)?订单"
)
_REFUND_ARRIVAL_SUBJECT = r"(?:退款|退钱|款项|金额|钱款|钱)"
_REFUND_ARRIVAL_STATUS = r"(?:已经?(?:成功)?(?:到账|退回)|成功到账)"
_REFUND_ARRIVAL = re.compile(rf"{_REFUND_ARRIVAL_SUBJECT}{_GAP}{{0,6}}{_REFUND_ARRIVAL_STATUS}")
# The arrival pattern can match across nearby words. Only qualify a direct
# arrival claim or the disclaimer's joined completion and arrival statuses.
_REFUND_ARRIVAL_DISCLAIMED = re.compile(
    rf"{_REFUND_ARRIVAL_SUBJECT}(?:\s*已完成\s*或\s*(?:资金|{_REFUND_ARRIVAL_SUBJECT}))?"
    rf"\s*{_REFUND_ARRIVAL_STATUS}"
)
# Immediately following a refund disclaimer, a contrasting clause can reuse
# the same subject as "资金" or omit it entirely.
_REFUND_ARRIVAL_CONTRASTED = re.compile(
    rf"\s*{_REFUND_CONTRAST}\s*(?:实际(?:上)?\s*)?(?:资金\s*)?{_REFUND_ARRIVAL_STATUS}"
)


def _refund_disclaims(match: re.Match, prefix: str) -> bool:
    negation = _REFUND_NEGATED.search(prefix)
    return negation is not None and negation["outer"] is None and (
        match.re is _REFUND_DONE or _REFUND_ARRIVAL_DISCLAIMED.fullmatch(match[0]) is not None
    )


def _contrasted_refund_arrival(clause: str, previous_clause: str) -> bool:
    contrasted = _REFUND_ARRIVAL_CONTRASTED.match(clause)
    if not contrasted or _NON_CLAIM_SUFFIX.match(clause[contrasted.end():]):
        return False

    for pattern in (_REFUND_DONE, _REFUND_ARRIVAL):
        for match in pattern.finditer(previous_clause):
            prefix = previous_clause[:match.start()]
            if (
                not _NEGATED.search(prefix)
                and not _NON_CLAIM_SUFFIX.match(previous_clause[match.end():])
                and _refund_disclaims(match, prefix)
            ):
                return True
    return False


def _claims(pattern: re.Pattern, text: str, *, refund: bool = False) -> bool:
    cleaned = re.sub(r"[*_`]", "", text or "").lower()
    clause_split = _REFUND_CLAUSE_SPLIT if refund else CLAUSE_SPLIT
    previous_clause = ""
    for clause in filter(str.strip, clause_split.split(cleaned)):
        if pattern is _REFUND_ARRIVAL and _contrasted_refund_arrival(clause, previous_clause):
            return True
        previous_clause = clause
        for match in pattern.finditer(clause):
            if _NON_CLAIM_SUFFIX.match(clause[match.end():]):
                continue
            prefix = clause[:match.start()]
            if _NEGATED.search(prefix):
                continue
            if refund and _refund_disclaims(match, prefix):
                continue
            return True
    return False


def refund_completion_claim(text: str) -> bool:
    return _claims(_REFUND_DONE, text, refund=True)


def cancel_completion_claim(text: str) -> bool:
    return _claims(_CANCEL_DONE, text)


def refund_arrival_claim(text: str) -> bool:
    return _claims(_REFUND_ARRIVAL, text, refund=True)


def _observed_statuses(tool_traces: list[dict], tool: str) -> list[str | None]:
    return [(trace.get("action_result") or {}).get("status")
            for trace in tool_traces or []
            if trace.get("tool_name") == tool and isinstance(trace.get("action_result"), dict)]


def evaluate_action_claims(reply: str, tool_traces: list[dict] | None) -> list[dict]:
    traces = list(tool_traces or [])
    completed = {trace.get("tool_name") for trace in traces
                 if (trace.get("action_result") or {}).get("status") == "completed"}
    warnings: list[dict] = []
    if refund_completion_claim(reply) and "request_refund" not in completed:
        warnings.append({
            "code": "refund_completed_without_execution",
            "kind": "action",
            "claimed": "refund_completed",
            "observed": _observed_statuses(traces, "request_refund"),
            "blocking": True,
        })
    if cancel_completion_claim(reply) and "request_cancel_order" not in completed:
        warnings.append({
            "code": "cancel_completed_without_execution",
            "kind": "action",
            "claimed": "cancel_completed",
            "observed": _observed_statuses(traces, "request_cancel_order"),
            "blocking": True,
        })
    if refund_arrival_claim(reply):
        # A simulated backend can complete an action but cannot prove that money
        # actually arrived, so this claim is never verifiable here.
        warnings.append({
            "code": "refund_arrival_unverifiable",
            "kind": "action",
            "claimed": "refund_arrived",
            "observed": _observed_statuses(traces, "request_refund"),
            "blocking": True,
        })
    return warnings
