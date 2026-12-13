"""Strict Pydantic & semantic validation for LLM-compiled rule sets."""

from __future__ import annotations

import re
from dataclasses import dataclass

from mini_mis.rules.models import (
    ALLOWED_FIELDS,
    ALLOWED_OPERATORS,
    CompiledRuleSet,
    Condition,
    ConditionGroup,
)


class RuleValidationError(ValueError):
    """Raised when a compiled rule set violates safety, schema, or semantic invariants."""


@dataclass(frozen=True)
class ValidationReport:
    """Result of validating a CompiledRuleSet."""

    is_valid: bool
    status: str  # 'valid' | 'valid_with_warnings'
    errors: tuple[str, ...]
    warnings: tuple[str, ...]


def _validate_condition(cond: Condition, *, rule_id: str, errors: list[str]) -> None:
    if cond.field not in ALLOWED_FIELDS:
        errors.append(f"Rule '{rule_id}': unsupported field '{cond.field}'")
    if cond.op not in ALLOWED_OPERATORS:
        errors.append(f"Rule '{rule_id}': unsupported operator '{cond.op}'")
    if cond.op == "regex":
        if not isinstance(cond.value, str) or not cond.value:
            errors.append(f"Rule '{rule_id}': regex operator requires non-empty string pattern")
        else:
            try:
                re.compile(cond.value)
            except re.error as exc:
                errors.append(f"Rule '{rule_id}': invalid regex '{cond.value}': {exc}")
    if cond.op in ("gt", "gte", "lt", "lte"):
        if isinstance(cond.value, bool) or not isinstance(cond.value, (int, float)):
            errors.append(
                f"Rule '{rule_id}': numeric comparison '{cond.op}' requires numeric value, got {cond.value!r}"
            )
    if cond.op in ("in", "not_in", "any_keyword"):
        if not isinstance(cond.value, list) or not cond.value:
            errors.append(f"Rule '{rule_id}': operator '{cond.op}' requires non-empty list")


def _validate_group(group: ConditionGroup, *, rule_id: str, errors: list[str]) -> None:
    for cond in group.all + group.any + group.not_conditions:
        _validate_condition(cond, rule_id=rule_id, errors=errors)


def validate_rule_set(ruleset: CompiledRuleSet) -> ValidationReport:
    """Validate operators, fields, regexes, IDs, and detect conflicts/ambiguities."""
    errors: list[str] = []
    warnings: list[str] = list(ruleset.ambiguity_diagnostics)

    seen_ids: set[str] = set()
    for rule_id in (
        [r.rule_id for r in ruleset.direction_rules]
        + [r.rule_id for r in ruleset.amount_rules]
        + [r.rule_id for r in ruleset.category_rules]
        + [r.rule_id for r in ruleset.flag_rules]
    ):
        if rule_id in seen_ids:
            errors.append(f"Duplicate rule_id '{rule_id}'")
        seen_ids.add(rule_id)

    for cat_rule in ruleset.category_rules:
        if not cat_rule.category.strip():
            errors.append(f"Category rule '{cat_rule.rule_id}' has blank category")
        _validate_group(cat_rule.condition, rule_id=cat_rule.rule_id, errors=errors)

    for flag_rule in ruleset.flag_rules:
        if not flag_rule.flag_name.strip():
            errors.append(f"Flag rule '{flag_rule.rule_id}' has blank flag_name")
        _validate_group(flag_rule.condition, rule_id=flag_rule.rule_id, errors=errors)

    # Detect identical condition signatures at the same priority assigning different categories
    sig_map: dict[tuple[int, str, str], str] = {}
    for cat_rule in ruleset.category_rules:
        sig = (
            cat_rule.priority,
            ",".join(sorted(cat_rule.sources)),
            cat_rule.condition.model_dump_json(),
        )
        prev_cat = sig_map.get(sig)
        if prev_cat is not None and prev_cat != cat_rule.category:
            errors.append(
                f"Contradictory category assignment at priority {cat_rule.priority}: "
                f"'{prev_cat}' vs '{cat_rule.category}' for identical condition"
            )
        sig_map[sig] = cat_rule.category

    if errors:
        raise RuleValidationError("; ".join(errors))

    status = "valid_with_warnings" if warnings else "valid"
    return ValidationReport(
        is_valid=True,
        status=status,
        errors=(),
        warnings=tuple(warnings),
    )
