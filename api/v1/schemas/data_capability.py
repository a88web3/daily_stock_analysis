# -*- coding: utf-8 -*-
"""Data source capability and dataset quality schemas."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


ProviderCapabilityStatus = Literal[
    "ok",
    "partial",
    "unconfigured",
    "unavailable",
    "unknown",
]
DatasetQualityStatus = Literal[
    "ok",
    "degraded",
    "partial",
    "unconfigured",
    "unavailable",
    "unknown",
    "stale",
]


class ProviderBreakerHealth(BaseModel):
    """DSA-04: live circuit-breaker evidence for one provider."""

    state: Literal["closed", "open", "half_open"] = Field(..., description="Breaker state (worst across its keys)")
    failures: int = Field(0, description="Consecutive failure count")
    cooldown_remaining_seconds: float = Field(0.0, description="Remaining cooldown while open")
    cooldown_active: bool = Field(False, description="Whether routing currently skips this provider")


class DataProviderCapability(BaseModel):
    """Visible capability metadata for one data provider."""

    name: str = Field(..., description="Stable provider token")
    label: str = Field("", description="Human-readable provider name")
    enabled: bool = Field(..., description="Whether the provider is enabled for runtime routing")
    configured: bool = Field(..., description="Whether required configuration is present")
    status: ProviderCapabilityStatus = Field(..., description="Configuration/runtime availability summary")
    priority: Optional[int] = Field(None, description="Runtime fetcher priority when available")
    markets: List[str] = Field(default_factory=list, description="Supported markets")
    datasets: List[str] = Field(default_factory=list, description="Supported dataset identifiers")
    dataset_markets: Dict[str, List[str]] = Field(
        default_factory=dict,
        description="Exact supported markets for each dataset; consumers must not infer a markets × datasets cross-product",
    )
    warnings: List[str] = Field(default_factory=list, description="Stable warning codes")
    last_error: Optional[str] = Field(None, description="Last known non-sensitive error summary")
    cooldown: Optional[bool] = Field(None, description="Whether the provider is currently in cooldown")
    # DSA-04 additions (all optional -> old clients/summaries keep working)
    health: Optional[ProviderBreakerHealth] = Field(
        None, description="Live breaker evidence merged from realtime/chip/daily breakers"
    )
    upstreams: List[str] = Field(
        default_factory=list, description="Shared upstream keys this provider depends on"
    )



class DataDatasetQuality(BaseModel):
    """Dataset-level quality view consumed by dashboards and data center."""

    dataset: str = Field(..., description="Stable dataset identifier")
    status: DatasetQualityStatus = Field(..., description="Current quality status")
    source: Optional[str] = Field(None, description="Selected source token when known")
    stale: Optional[bool] = Field(None, description="Whether the data is known stale")
    last_success: Optional[str] = Field(None, description="Last successful load timestamp")
    last_error: Optional[str] = Field(None, description="Last non-sensitive error summary")
    fallback_from: List[str] = Field(default_factory=list, description="Earlier priority sources skipped before selected source")
    coverage: Optional[Dict[str, Any]] = Field(None, description="Optional dataset coverage summary")
    warnings: List[str] = Field(default_factory=list, description="Stable warning codes")


class DataPriorityView(BaseModel):
    """Configured provider order for one usage scenario."""

    scenario: str = Field(..., description="Stable scenario identifier")
    providers: List[str] = Field(default_factory=list, description="Configured provider/source tokens")
    source: str = Field("", description="Where this priority list comes from")
    warnings: List[str] = Field(default_factory=list, description="Stable warning codes")


class DataUpstreamView(BaseModel):
    """DSA-04: shared-upstream grouping (多 SDK ≠ 独立容灾)."""

    key: str
    label: str = ""
    providers: List[str] = Field(default_factory=list)
    states: Dict[str, str] = Field(default_factory=dict)
    shared_failure_active: bool = Field(
        False, description="More than one provider on this upstream is open/unavailable"
    )
    degraded_providers: List[str] = Field(default_factory=list)
    note: str = ""


class DataCapabilityOverviewResponse(BaseModel):
    """Read-only data capability and dataset quality overview."""

    as_of: str
    providers: List[DataProviderCapability] = Field(default_factory=list)
    datasets: List[DataDatasetQuality] = Field(default_factory=list)
    priorities: List[DataPriorityView] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    upstreams: List[DataUpstreamView] = Field(default_factory=list)
