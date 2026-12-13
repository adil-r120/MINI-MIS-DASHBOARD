"""LLM provider interface and Google Gen AI SDK structured-output compiler."""

from __future__ import annotations

import os
from typing import Protocol

from mini_mis.rules.models import ALLOWED_FIELDS, ALLOWED_OPERATORS, CompiledRuleSet

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash"


class RuleCompilationError(RuntimeError):
    """Raised when LLM rule compilation fails or API credentials are missing."""


class RuleCompilerProvider(Protocol):
    """Interface for natural-language to CompiledRuleSet providers."""

    model_name: str

    def compile_rules(self, rules_markdown: str) -> CompiledRuleSet:
        """Convert plain-English financial rules into a CompiledRuleSet."""
        ...


def build_compiler_prompt(rules_markdown: str) -> str:
    """Build a minimal, data-free prompt containing only schema info and rule text."""
    return (
        "You are a financial rule compiler. Convert the plain-English accounting rules below "
        "into a structured CompiledRuleSet JSON object.\n"
        "FIELD SEMANTICS (use exact runtime values):\n"
        f"- Allowed sources: sap, tally, bank\n"
        f"- Allowed condition fields: {sorted(ALLOWED_FIELDS)}\n"
        f"- Allowed condition operators: {sorted(ALLOWED_OPERATORS)}\n"
        "- document_type: SAP value is 'Sales' or 'Purchase' (not 'sales_invoice').\n"
        "- voucher_type: Tally value is 'Receipt', 'Payment', or 'Journal'.\n"
        "- text: combined searchable text (SAP: party_name + reference; Tally: party_ledger + narration; "
        "Bank: description + ref_cheque_no). Always use field='text' (not 'description' alone) for "
        "keyword matching across Tally and Bank (operating categories, bank charges, interest, cheque/chq).\n"
        "- party_type: 'customer', 'vendor', or empty if unresolved.\n"
        "- party_name: resolved SAP canonical party name (when party_id is resolved).\n"
        "- direction: 'in' or 'out'.\n"
        "COMPILATION GUIDELINES:\n"
        "- Do NOT invent categories, thresholds, or flags not stated in the rules.\n"
        "- Do NOT add a blanket catch-all category for all Purchase invoices before specific vendor rules.\n"
        "- If any rule is ambiguous or contradictory, record a concise note in ambiguity_diagnostics.\n"
        "- Order category_rules by ascending priority (lower number = evaluated first; more specific rules first). "
        "Note: any_keyword uses case-insensitive substring matching, so avoid short stems that collide with "
        "unrelated words (e.g. do NOT include 'labor' which matches 'laboratory'; put Professional fees and "
        "Equipment hire before Subcontract, and put Bank charges before Statutory so 'charges + GST' is not "
        "misclassified as Statutory). For Subcontract vs Materials when both mention 'electrical', match "
        "contractor/service terms ('contractor', 'labour', 'shuttering', 'bar bending', 'fabrication', 'painting', "
        "'earthwork') for Subcontract rather than bare 'electrical'.\n"
        "- For vendor category rules based on supplier type/keywords, check party_type == 'vendor' and "
        "party_name any_keyword [...].\n"
        "- When a rule lists descriptive phrases or domain terms (e.g. 'ready-mix concrete', 'plumbing items', "
        "'work contractors', 'security services', 'testing labs', 'transport, fuel', 'loan instalments'), "
        "include concise root/stem keywords, standard abbreviations, and common Indian business/banking "
        "synonyms (e.g. 'rmc', 'concrete', 'plumbing', 'contractor', 'security', 'testing', 'lab', "
        "'logistics', 'roadlines', 'carriers', 'freight', 'diesel', 'petrol', 'chq', 'clg', 'emi') so real "
        "party names and narrations match.\n"
        "- For customer receipts/collections, set sources=['tally', 'bank'] (NOT 'sap') and check "
        "direction == 'in' and party_type == 'customer'.\n"
        "- For non-vendor operating rules (e.g. Payroll, Statutory, Rent, Finance cost) and bank charges/interest, "
        "prefer sources=['tally', 'bank'] so SAP vendor invoices are not misclassified by generic words.\n"
        "- For interest income, include both ['tally', 'bank'] in sources if interest can appear in either.\n"
        "- For cheque flags across Tally and Bank, match field='text' with any_keyword ['cheque', 'chq', 'clg', 'clearing'] "
        "(or transfer_mode == 'cheque'), rather than relying on ref_cheque_no.\n"
        "\n--- RULES TEXT ---\n"
        f"{rules_markdown}\n"
    )


class GeminiRuleCompilerProvider:
    """Compiles natural-language rules once using the official google-genai SDK."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model_name: str | None = None,
        max_retries: int = 2,
    ) -> None:
        self._api_key = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
        self.model_name = (
            model_name
            or os.environ.get("GEMINI_MODEL", "").strip()
            or DEFAULT_GEMINI_MODEL
        )
        self._max_retries = max_retries

    def compile_rules(self, rules_markdown: str) -> CompiledRuleSet:
        """Call Gemini structured output once to compile rules_markdown into CompiledRuleSet."""
        if not self._api_key:
            raise RuleCompilationError(
                "GEMINI_API_KEY environment variable is not set. "
                "Set GEMINI_API_KEY to compile natural-language rules with Gemini."
            )

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self._api_key)
        prompt = build_compiler_prompt(rules_markdown)
        last_err: Exception | None = None

        for _ in range(self._max_retries):
            try:
                response = client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.0,
                        response_mime_type="application/json",
                        response_schema=CompiledRuleSet,
                    ),
                )
                if getattr(response, "parsed", None) is not None:
                    parsed = response.parsed
                    if isinstance(parsed, CompiledRuleSet):
                        return parsed
                    return CompiledRuleSet.model_validate(parsed)
                if response.text:
                    return CompiledRuleSet.model_validate_json(response.text)
                raise RuleCompilationError("Gemini returned an empty response.")
            except Exception as exc:
                last_err = exc

        raise RuleCompilationError(f"Gemini rule compilation failed: {last_err}") from last_err
