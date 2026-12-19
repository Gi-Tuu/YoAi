"""证据基础设施包 · M2 前置。

只消费真实 Core 事件流，不伪造证据。
"""

from yoai._lazy import package_dir, resolve_lazy

_LAZY_EXPORTS = {
    "ExecutionEvidence": ("yoai.evidence.models", "ExecutionEvidence"),
    "Attribution": ("yoai.evidence.models", "Attribution"),
    "FeedbackSignal": ("yoai.evidence.models", "FeedbackSignal"),
    "SAMPLE_EVOLUTION": ("yoai.evidence.models", "SAMPLE_EVOLUTION"),
    "SAMPLE_VALIDATION": ("yoai.evidence.models", "SAMPLE_VALIDATION"),
    "SAMPLE_TRIAL": ("yoai.evidence.models", "SAMPLE_TRIAL"),
    "SAMPLE_CLASSES": ("yoai.evidence.models", "SAMPLE_CLASSES"),
    "ATTRIBUTION_CAPABILITY": ("yoai.evidence.models", "ATTRIBUTION_CAPABILITY"),
    "ATTRIBUTION_ROUTING": ("yoai.evidence.models", "ATTRIBUTION_ROUTING"),
    "ATTRIBUTION_ENVIRONMENT": ("yoai.evidence.models", "ATTRIBUTION_ENVIRONMENT"),
    "ATTRIBUTION_NONE": ("yoai.evidence.models", "ATTRIBUTION_NONE"),
    "ExecutionEvidenceCollector": ("yoai.evidence.collector", "ExecutionEvidenceCollector"),
    "EvidenceStore": ("yoai.evidence.store", "EvidenceStore"),
    "FeedbackStore": ("yoai.evidence.feedback", "FeedbackStore"),
    "BoundaryReport": ("yoai.evidence.boundary", "BoundaryReport"),
    "BoundaryRow": ("yoai.evidence.boundary", "BoundaryRow"),
    "build_boundary_report": ("yoai.evidence.boundary", "build_boundary_report"),
    "AttributionEngine": ("yoai.evidence.attribution", "AttributionEngine"),
    "BenchmarkLab": ("yoai.evidence.benchmark_lab", "BenchmarkLab"),
    "EvaluationReport": ("yoai.evidence.benchmark_lab", "EvaluationReport"),
    "BoundaryResult": ("yoai.evidence.benchmark_lab", "BoundaryResult"),
    "wilson_interval": ("yoai.evidence.benchmark_lab", "wilson_interval"),
}

__all__ = [
    "ExecutionEvidence", "Attribution", "FeedbackSignal",
    "SAMPLE_EVOLUTION", "SAMPLE_VALIDATION", "SAMPLE_CLASSES",
    "ATTRIBUTION_CAPABILITY", "ATTRIBUTION_ROUTING",
    "ATTRIBUTION_ENVIRONMENT", "ATTRIBUTION_NONE",
    "ExecutionEvidenceCollector", "EvidenceStore", "FeedbackStore", "AttributionEngine",
    "BoundaryReport", "BoundaryRow", "build_boundary_report",
    "BenchmarkLab", "EvaluationReport", "BoundaryResult", "wilson_interval",
]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)