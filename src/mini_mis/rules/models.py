"""Pydantic schemas for executable natural-language financial rules."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ALLOWED_SOURCES = frozenset({"sap", "tally", "bank"})
ALLOWED_OPERATORS = frozenset(
    {
        "eq",
        "ne",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "not_in",
        "contains",
        "icontains",
        "any_keyword",
        "regex",
        "is_empty",
        "not_empty",
        "is_true",
        "is_false",
    }
)
ALLOWED_FIELDS = frozenset(
    {
        "source",
        "document_type",
        "voucher_type",
        "direction",
        "amount",
        "has_party",
        "party_type",
        "party_name",
        "text",
        "narration",
        "description",
        "party_ledger",
        "ref_cheque_no",
        "transfer_mode",
        "has_reference",
        "reference_count",
    }
)


class Condition(BaseModel):
    """Atomic predicate evaluated against a normalized source record context."""

    field: str
    op: str
    value: str | float | int | bool | list[str] | None = None


class ConditionGroup(BaseModel):
    """Boolean combination of atomic predicates (AND / OR / NOT)."""

    all: list[Condition] = Field(default_factory=list)
    any: list[Condition] = Field(default_factory=list)
    not_conditions: list[Condition] = Field(default_factory=list)


class DirectionRule(BaseModel):
    """Maps a source field value to standardized 'in' or 'out' direction."""

    rule_id: str
    source: Literal["sap", "tally", "bank"]
    source_field: str
    equals: str | None = None
    direction: Literal["in", "out"]


class AmountRule(BaseModel):
    """Selects the source monetary field and enforces positive magnitude."""

    rule_id: str
    source: Literal["sap", "tally", "bank"]
    amount_field: str
    absolute_positive: bool = True


class PartyRuleConfig(BaseModel):
    """Controls canonical SAP party resolution."""

    rule_id: str = "party_master_resolution"
    resolve_from_sap_master: bool = True
    blank_if_unresolved: bool = True


class ReferenceRuleConfig(BaseModel):
    """Configurable reference extraction and normalization specification."""

    rule_id: str = "reference_normalization"
    customer_prefix: str = "INV-"
    vendor_pattern_template: str = "{prefix}/{number}/26-27"
    require_sap_party_match: bool = True
    separator: str = ";"
    sort_refs: bool = True


class CategoryRule(BaseModel):
    """Priority-ordered category assignment rule."""

    rule_id: str
    priority: int = 100
    description: str = ""
    sources: list[Literal["sap", "tally", "bank"]] = Field(
        default_factory=lambda: ["sap", "tally", "bank"]
    )
    condition: ConditionGroup = Field(default_factory=ConditionGroup)
    category: str
    source_rule_text: str = ""


class FlagRule(BaseModel):
    """Flagging rule evaluated against standardized record attributes."""

    rule_id: str
    description: str = ""
    flag_name: str
    sources: list[Literal["sap", "tally", "bank"]] = Field(
        default_factory=lambda: ["sap", "tally", "bank"]
    )
    condition: ConditionGroup
    source_rule_text: str = ""


class DateFieldMapping(BaseModel):
    """Maps each source to the date column used as txn_date."""

    sap: str = "posting_date"
    tally: str = "voucher_date"
    bank: str = "txn_date"


class CompiledRuleSet(BaseModel):
    """Complete validated executable rule set compiled from natural-language rules."""

    schema_version: str = "1.0"
    date_field_by_source: DateFieldMapping = Field(default_factory=DateFieldMapping)
    direction_rules: list[DirectionRule] = Field(default_factory=list)
    amount_rules: list[AmountRule] = Field(default_factory=list)
    party_rule: PartyRuleConfig = Field(default_factory=PartyRuleConfig)
    reference_rule: ReferenceRuleConfig = Field(default_factory=ReferenceRuleConfig)
    category_rules: list[CategoryRule] = Field(default_factory=list)
    default_category: str = "Uncategorized"
    flag_rules: list[FlagRule] = Field(default_factory=list)
    ambiguity_diagnostics: list[str] = Field(default_factory=list)
