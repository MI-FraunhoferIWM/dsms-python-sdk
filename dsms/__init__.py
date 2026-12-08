"""DSMS top module"""

from dsms.apps import AppConfig
from dsms.core.configuration import Configuration
from dsms.core.dsms import DSMS
from dsms.knowledge.kitem import KItem, KItemCompactedModel
from dsms.knowledge.ktype import KType, ProcessSchema
from dsms.knowledge.search import KItemSearchResult, SearchResult

# Search results refer to KItem, which only exists once it is imported above.
KItemSearchResult.model_rebuild()
SearchResult.model_rebuild()

__all__ = [
    "DSMS",
    "Configuration",
    "KItem",
    "KType",
    "AppConfig",
    "KItemCompactedModel",
    "ProcessSchema",
]
