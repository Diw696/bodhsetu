"""External knowledge discovery: official pages and background references.

Used only when the stored documents cannot answer (or are about someone else's
situation). Evidence from here is rendered, labelled and citation-checked
exactly like a stored clause, and carries its URL, title, as-of date and the
moment it was fetched. See ``discovery.py``.
"""

from rag_module.external.discovery import ExternalDiscovery, ExternalResult
from rag_module.external.registry import ALLOWED_HOSTS, OFFICIAL_SOURCES, is_allowed_url

__all__ = [
    "ALLOWED_HOSTS",
    "OFFICIAL_SOURCES",
    "ExternalDiscovery",
    "ExternalResult",
    "is_allowed_url",
]
