"""Distributor clients that all return the same PartRecord shape."""

from .base import DistributorError, Offer, PartRecord, merge_records, norm_mpn
from .registry import available_sources, get_part, search_parts

__all__ = [
    "DistributorError",
    "Offer",
    "PartRecord",
    "merge_records",
    "norm_mpn",
    "available_sources",
    "get_part",
    "search_parts",
]
