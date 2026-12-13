"""Ingestion package for parsing, validating, and loading CSV/JSON inputs."""

from mini_mis.ingestion.pipeline import IngestionReport, run_ingestion

__all__ = ["IngestionReport", "run_ingestion"]
