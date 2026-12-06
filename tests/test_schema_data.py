"""Pytest for the semantic schema data of a KItem.

The backend (DSMS 5.1) returns ``semantic_schema_data`` with every KItem.
``schema_data`` is a deprecated alias until DSMS SDK 6.0.
"""

from urllib.parse import urljoin
from uuid import uuid4

import pytest
import responses

SCHEMA_ID = "dataset/timeseries/CSVW"
CONTENT = {"type": ["dcat:Dataset"], "label": "Example dataset"}


def _register_kitem(custom_address, with_schema_data=True):
    """Register a new KItem and its (missing) dataframe; return its id.

    Each test gets its own KItem id: the DSMS session caches KItems.
    """
    kitem_id = str(uuid4())
    payload = {"id": kitem_id, "name": "example", "ktype_id": "dataset"}
    if with_schema_data:
        payload["semantic_schema_data"] = [
            {"kitem_id": kitem_id, "schema_id": SCHEMA_ID, "content": CONTENT}
        ]
    responses.add(
        responses.GET,
        urljoin(custom_address, f"api/knowledge/kitems/{kitem_id}"),
        json=payload,
        status=200,
    )
    responses.add(
        responses.GET,
        urljoin(custom_address, f"api/knowledge/data/{kitem_id}"),
        status=404,
    )
    return kitem_id


def _dsms(custom_address):
    from dsms.core.dsms import DSMS

    with pytest.warns(UserWarning, match="No authentication details"):
        return DSMS(host_url=custom_address)


def _schema_data_url(custom_address, kitem_id):
    return urljoin(
        custom_address,
        f"api/knowledge/kitems/{kitem_id}/schema-data/{SCHEMA_ID}",
    )


@responses.activate
def test_get_kitem_reads_semantic_schema_data(custom_address):
    """A KItem read from the backend carries its entries."""
    kitem_id = _register_kitem(custom_address)
    dsms = _dsms(custom_address)

    kitem = dsms[kitem_id]

    entries = kitem.semantic_schema_data
    assert [entry.schema_id for entry in entries] == [SCHEMA_ID]
    assert entries[0].content == CONTENT


@responses.activate
def test_semantic_schema_data_not_loaded_from_older_backend(custom_address):
    """Without the entries in the response, the field stays None."""
    kitem_id = _register_kitem(custom_address, with_schema_data=False)
    dsms = _dsms(custom_address)

    kitem = dsms[kitem_id]

    assert kitem.semantic_schema_data is None


@responses.activate
def test_update_deletes_removed_entry(custom_address):
    """An entry removed locally is deleted in the backend on commit."""
    from dsms.knowledge.utils import _get_kitem, _update_schema_data

    kitem_id = _register_kitem(custom_address)
    dsms = _dsms(custom_address)
    kitem = dsms[kitem_id]
    old_kitem = _get_kitem(dsms, kitem_id, as_json=True)
    delete = responses.add(
        responses.DELETE,
        _schema_data_url(custom_address, kitem_id),
        status=204,
    )

    kitem.semantic_schema_data = []
    _update_schema_data(kitem, old_kitem)

    assert delete.call_count == 1


@responses.activate
def test_update_skips_unchanged_entry(custom_address):
    """An unchanged entry is not sent again on commit."""
    from dsms.knowledge.utils import _get_kitem, _update_schema_data

    kitem_id = _register_kitem(custom_address)
    dsms = _dsms(custom_address)
    kitem = dsms[kitem_id]
    old_kitem = _get_kitem(dsms, kitem_id, as_json=True)
    put = responses.add(
        responses.PUT,
        _schema_data_url(custom_address, kitem_id),
        json={},
        status=200,
    )

    _update_schema_data(kitem, old_kitem)

    assert put.call_count == 0


@responses.activate
def test_schema_data_is_a_deprecated_alias(custom_address):
    """The old name still works, with a DeprecationWarning."""
    kitem_id = _register_kitem(custom_address)
    dsms = _dsms(custom_address)
    kitem = dsms[kitem_id]

    with pytest.warns(DeprecationWarning, match="semantic_schema_data"):
        assert kitem.schema_data == kitem.semantic_schema_data

    with pytest.warns(DeprecationWarning, match="semantic_schema_data"):
        kitem.schema_data = []
    assert kitem.semantic_schema_data == []


@responses.activate
def test_schema_data_keyword_is_deprecated(custom_address):
    """KItem(schema_data=...) still works, with a DeprecationWarning."""
    from dsms.knowledge.kitem import KItem

    _dsms(custom_address)
    kitem_id = str(uuid4())
    responses.add(
        responses.GET,
        urljoin(custom_address, f"api/knowledge/data/{kitem_id}"),
        status=404,
    )
    entry = {"schema_id": SCHEMA_ID, "content": CONTENT}

    with pytest.warns(DeprecationWarning, match="semantic_schema_data"):
        kitem = KItem(
            id=kitem_id,
            name="example",
            ktype_id="dataset",
            schema_data=[entry],
        )

    assert kitem.semantic_schema_data[0].schema_id == SCHEMA_ID


@responses.activate
def test_get_schema_data_is_deprecated(custom_address):
    """dms.get_schema_data still works, with a DeprecationWarning."""
    kitem_id = str(uuid4())
    responses.add(
        responses.GET,
        urljoin(
            custom_address, f"api/knowledge/kitems/{kitem_id}/schema-data"
        ),
        json=[
            {"kitem_id": kitem_id, "schema_id": SCHEMA_ID, "content": CONTENT}
        ],
        status=200,
    )
    dsms = _dsms(custom_address)

    with pytest.warns(DeprecationWarning, match="get_semantic_schema_data"):
        entries = dsms.get_schema_data(kitem_id)

    assert [entry.schema_id for entry in entries] == [SCHEMA_ID]
