"""Tests for the search results"""

from dsms.knowledge.search import SearchResult


def test_search_result_without_kitem_in_scope():
    """A search result can be built where KItem is not imported.

    Its hits refer to KItem, which is only known once the package is loaded.
    """
    result = SearchResult(hits=[], total_count=0)

    assert result.total_count == 0
