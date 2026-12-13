"""Deterministic condition evaluator for compiled natural-language rules."""

from __future__ import annotations

import re
from typing import Any

from mini_mis.rules.models import Condition, ConditionGroup


def _eval_condition(cond: Condition, ctx: dict[str, Any]) -> bool:
    """Evaluate a single atomic Condition against a record context dict."""
    actual = ctx.get(cond.field)
    op = cond.op
    target = cond.value

    if op == "is_empty":
        return actual is None or str(actual).strip() == ""
    if op == "not_empty":
        return actual is not None and str(actual).strip() != ""
    if op == "is_true":
        return bool(actual) is True
    if op == "is_false":
        return bool(actual) is False

    if op == "eq":
        if isinstance(actual, str) and isinstance(target, str):
            return actual.strip().lower() == target.strip().lower()
        return actual == target
    if op == "ne":
        if isinstance(actual, str) and isinstance(target, str):
            return actual.strip().lower() != target.strip().lower()
        return actual != target

    if op in ("gt", "gte", "lt", "lte"):
        if actual is None or target is None:
            return False
        a_num = float(actual)
        t_num = float(target)
        if op == "gt":
            return a_num > t_num
        if op == "gte":
            return a_num >= t_num
        if op == "lt":
            return a_num < t_num
        return a_num <= t_num

    if op == "in":
        items = [str(x).strip().lower() for x in (target or [])]
        return str(actual or "").strip().lower() in items
    if op == "not_in":
        items = [str(x).strip().lower() for x in (target or [])]
        return str(actual or "").strip().lower() not in items

    if op == "contains":
        return str(target or "") in str(actual or "")
    if op == "icontains":
        return str(target or "").lower() in str(actual or "").lower()

    if op == "any_keyword":
        haystack = str(actual or "").lower()
        for kw in target or []:
            kw_l = str(kw).strip().lower()
            if not kw_l:
                continue
            pattern = rf"\b{re.escape(kw_l)}(?:s|es)?\b" if len(kw_l) <= 3 else rf"\b{re.escape(kw_l)}"
            if re.search(pattern, haystack):
                return True
        return False

    if op == "regex":
        return bool(re.search(str(target or ""), str(actual or ""), re.IGNORECASE))

    raise ValueError(f"Unsupported operator: {op}")


def evaluate_condition_group(group: ConditionGroup, ctx: dict[str, Any]) -> bool:
    """Evaluate a ConditionGroup (all=AND, any=OR, not_conditions=NOT)."""
    if group.all and not all(_eval_condition(c, ctx) for c in group.all):
        return False
    if group.any and not any(_eval_condition(c, ctx) for c in group.any):
        return False
    if group.not_conditions and any(_eval_condition(c, ctx) for c in group.not_conditions):
        return False
    return True
