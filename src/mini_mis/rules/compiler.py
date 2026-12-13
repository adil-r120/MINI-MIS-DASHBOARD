"""Rule compilation orchestrator with content-hash caching and review artifact export."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mini_mis.database.models import RuleSet
from mini_mis.rules.llm_provider import GeminiRuleCompilerProvider, RuleCompilerProvider
from mini_mis.rules.models import CompiledRuleSet
from mini_mis.rules.validator import ValidationReport, validate_rule_set

COMPILER_SCHEMA_VERSION = "1.0"


@dataclass(frozen=True)
class CompilationResult:
    """Result of compiling or loading a cached RuleSet."""

    rule_set_id: int
    rules_hash: str
    compiled_rules: CompiledRuleSet
    validation: ValidationReport
    from_cache: bool
    compiler_model: str
    compiled_artifact_path: Path | None = None


def compute_rules_hash(rules_text: str) -> str:
    """Compute a stable SHA-256 hash of normalized rule text and compiler schema version."""
    normalized = rules_text.replace("\r\n", "\n").strip()
    payload = f"schema={COMPILER_SCHEMA_VERSION}\n{normalized}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def export_compiled_rules_artifact(
    compiled: CompiledRuleSet,
    validation: ValidationReport,
    rules_hash: str,
    compiler_model: str,
    output_dir: Path,
) -> Path:
    """Write human-readable output/compiled_rules.json for inspection before/after review."""
    output_dir.mkdir(parents=True, exist_ok=True)
    out_file = output_dir / "compiled_rules.json"
    artifact = {
        "rules_hash": rules_hash,
        "schema_version": compiled.schema_version,
        "compiler_model": compiler_model,
        "validation": {
            "status": validation.status,
            "warnings": list(validation.warnings),
        },
        "compiled_rules": compiled.model_dump(),
    }
    out_file.write_text(json.dumps(artifact, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out_file


def compile_or_load_rules(
    session: Session,
    rules_path: Path,
    output_dir: Path,
    *,
    provider: RuleCompilerProvider | None = None,
) -> CompilationResult:
    """Load cached validated RuleSet by rules_hash, or compile once via provider."""
    if not rules_path.exists():
        raise FileNotFoundError(f"Rules file not found: {rules_path}")

    rules_text = rules_path.read_text(encoding="utf-8")
    rules_hash = compute_rules_hash(rules_text)

    existing = session.scalars(
        select(RuleSet).where(RuleSet.rules_hash == rules_hash)
    ).first()
    if existing is not None:
        compiled = CompiledRuleSet.model_validate_json(existing.compiled_rules_json)
        validation = validate_rule_set(compiled)
        artifact_path = export_compiled_rules_artifact(
            compiled, validation, rules_hash, existing.compiler_model, output_dir
        )
        return CompilationResult(
            rule_set_id=existing.id,
            rules_hash=rules_hash,
            compiled_rules=compiled,
            validation=validation,
            from_cache=True,
            compiler_model=existing.compiler_model,
            compiled_artifact_path=artifact_path,
        )

    active_provider = provider if provider is not None else GeminiRuleCompilerProvider()
    compiled = active_provider.compile_rules(rules_text)
    validation = validate_rule_set(compiled)

    rs = RuleSet(
        rules_hash=rules_hash,
        schema_version=compiled.schema_version,
        compiled_rules_json=compiled.model_dump_json(),
        validation_status=validation.status,
        compiler_model=active_provider.model_name,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    session.add(rs)
    session.flush()

    artifact_path = export_compiled_rules_artifact(
        compiled, validation, rules_hash, active_provider.model_name, output_dir
    )
    return CompilationResult(
        rule_set_id=rs.id,
        rules_hash=rules_hash,
        compiled_rules=compiled,
        validation=validation,
        from_cache=False,
        compiler_model=active_provider.model_name,
        compiled_artifact_path=artifact_path,
    )
