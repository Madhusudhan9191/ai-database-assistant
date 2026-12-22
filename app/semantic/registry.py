"""
Semantic Layer — YAML-Driven Metric Registry & Business Glossary
================================================================
Replaces the hardcoded MetricRegistryService with a YAML-driven registry
that includes join paths, alias maps, and a business glossary.

Usage:
    from app.semantic.registry import SemanticRegistry

    registry = SemanticRegistry()
    # Resolve metrics mentioned in a user question
    metrics = registry.resolve_for_question("What's our denial rate this month?")
    # Get the context block to inject into the LLM prompt
    context = registry.format_metric_context(metrics)
"""

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class MetricDefinition(BaseModel):
    """A single business metric with its SQL formula and join requirements."""
    name: str
    description: str
    formula: str
    tables: List[str]
    join_path: Optional[str] = None
    alias_map: Dict[str, str] = Field(default_factory=dict)
    aggregation: str = "SUM"
    unit: str = ""


class GlossaryEntry(BaseModel):
    """Maps a natural language term to a canonical metric name."""
    term: str
    maps_to: str
    note: Optional[str] = None


class SemanticRegistry:
    """
    Loads metric definitions and business glossary from YAML files.
    Resolves metrics for user questions and formats context for LLM prompts.
    """

    def __init__(self, definitions_dir: str = None):
        if definitions_dir is None:
            definitions_dir = str(
                Path(__file__).parent / "definitions"
            )
        self.definitions_dir = definitions_dir
        self.metrics: Dict[str, MetricDefinition] = {}
        self.glossary: List[GlossaryEntry] = []
        self._term_to_metric: Dict[str, str] = {}
        self._load_all()

    def _load_all(self):
        """Load all YAML definition files from the definitions directory."""
        definitions_path = Path(self.definitions_dir)
        if not definitions_path.exists():
            logger.warning(f"Semantic definitions directory not found: {definitions_path}")
            return

        for yaml_file in definitions_path.glob("*.yaml"):
            try:
                self._load_file(yaml_file)
            except Exception as exc:
                logger.error(f"Failed to load semantic definition {yaml_file}: {exc}")

        logger.info(
            f"Semantic registry loaded: {len(self.metrics)} metrics, "
            f"{len(self.glossary)} glossary terms from {definitions_path}"
        )

    def _load_file(self, path: Path):
        """Load a single YAML definition file."""
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)

        if not data:
            return

        # Load metrics
        for metric_data in data.get("metrics", []):
            metric = MetricDefinition(**metric_data)
            key = metric.name.lower().replace(" ", "_")
            self.metrics[key] = metric

        # Load glossary
        for entry_data in data.get("glossary", []):
            entry = GlossaryEntry(**entry_data)
            self.glossary.append(entry)
            self._term_to_metric[entry.term.lower()] = entry.maps_to

    def get_metric(self, name: str) -> Optional[MetricDefinition]:
        """Look up a metric by its canonical name."""
        return self.metrics.get(name.lower().replace(" ", "_"))

    def resolve_for_question(self, question: str) -> List[MetricDefinition]:
        """
        Resolve applicable metrics from a user question.

        Strategy:
        1. Check glossary terms against the question (longest match first)
        2. Check metric names directly
        3. Return unique matched metrics
        """
        q_lower = question.lower()
        matched_keys = set()

        # 1. Glossary term matching (longest terms first to avoid partial matches)
        sorted_terms = sorted(self._term_to_metric.keys(), key=len, reverse=True)
        for term in sorted_terms:
            if term in q_lower:
                metric_name = self._term_to_metric[term]
                matched_keys.add(metric_name)

        # 2. Direct metric name matching
        for key, metric in self.metrics.items():
            name_lower = metric.name.lower()
            # Check if any significant word from the metric name appears
            name_words = [w for w in name_lower.split("_") if len(w) > 3]
            if any(word in q_lower for word in name_words):
                matched_keys.add(key)

        # Resolve keys to MetricDefinition objects
        results = []
        for key in matched_keys:
            metric = self.metrics.get(key)
            if metric:
                results.append(metric)

        return results

    def format_metric_context(self, metrics: List[MetricDefinition]) -> str:
        """
        Format resolved metrics into a context block for the LLM prompt.

        This block tells the LLM exactly how to compute each metric,
        including the correct join path and alias conventions.
        """
        if not metrics:
            return ""

        lines = [
            "==================================================",
            "SEMANTIC LAYER — BUSINESS METRIC DEFINITIONS",
            "==================================================",
            "Use these exact formulas when the user's question matches these metrics.",
            "Do NOT invent alternative formulas. Use the specified join paths and aliases.",
            "",
        ]

        for metric in metrics:
            lines.append(f"METRIC: {metric.name}")
            lines.append(f"  Description: {metric.description.strip()}")
            lines.append(f"  SQL Formula: {metric.formula.strip()}")
            if metric.join_path:
                lines.append(f"  Required JOIN: {metric.join_path.strip()}")
            if metric.alias_map:
                aliases = ", ".join(f"{table} AS {alias}" for table, alias in metric.alias_map.items())
                lines.append(f"  Aliases: {aliases}")
            if metric.unit:
                lines.append(f"  Unit: {metric.unit}")
            lines.append("")

        return "\n".join(lines)

    def get_all_metrics(self) -> List[MetricDefinition]:
        """Return all registered metrics."""
        return list(self.metrics.values())

    def get_glossary(self) -> List[GlossaryEntry]:
        """Return all glossary entries."""
        return list(self.glossary)


# Module-level singleton
_registry: Optional[SemanticRegistry] = None


def get_semantic_registry() -> SemanticRegistry:
    """Returns the singleton SemanticRegistry instance."""
    global _registry
    if _registry is None:
        _registry = SemanticRegistry()
    return _registry
