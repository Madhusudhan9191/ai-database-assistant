import logging
from typing import Dict, List, Optional
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class ExecutableMetric(BaseModel):
    name: str
    description: str
    formula: str
    dependencies: List[str]
    aggregation: str = "SUM"


class MetricRegistryService:
    """Registry managing executable business metric formulas and required table dependencies."""

    def __init__(self):
        self.metrics: Dict[str, ExecutableMetric] = {}
        self._register_default_metrics()

    def register_metric(self, metric: ExecutableMetric):
        key = metric.name.lower()
        self.metrics[key] = metric
        logger.info(f"Registered metric '{metric.name}': {metric.formula}")

    def get_metric(self, metric_name: str) -> Optional[ExecutableMetric]:
        return self.metrics.get(metric_name.lower())

    def resolve_metrics_for_question(self, question: str) -> List[ExecutableMetric]:
        """Resolves applicable executable metrics from user question text."""
        matched: List[ExecutableMetric] = []
        q_low = question.lower()

        for key, metric in self.metrics.items():
            if key in q_low or any(alias in q_low for alias in metric.name.lower().split()):
                matched.append(metric)

        return matched

    def _register_default_metrics(self):
        self.register_metric(
            ExecutableMetric(
                name="Total Revenue",
                description="Total rent amount collected from tenants",
                formula="SUM(payments.amount)",
                dependencies=["payments"],
                aggregation="SUM"
            )
        )
        self.register_metric(
            ExecutableMetric(
                name="Total Expenses",
                description="Total operational expenses incurred across properties",
                formula="SUM(expenses.amount)",
                dependencies=["expenses"],
                aggregation="SUM"
            )
        )
        self.register_metric(
            ExecutableMetric(
                name="Net Income",
                description="Total revenue collected minus total operational expenses",
                formula="SUM(payments.amount) - SUM(expenses.amount)",
                dependencies=["payments", "expenses"],
                aggregation="SUM"
            )
        )
        self.register_metric(
            ExecutableMetric(
                name="Late Fees",
                description="Total overdue late fee charges collected",
                formula="SUM(payments.late_fee)",
                dependencies=["payments"],
                aggregation="SUM"
            )
        )
