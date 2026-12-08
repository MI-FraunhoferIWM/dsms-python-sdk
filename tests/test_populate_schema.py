"""populate_schema sends the OO-LD document; the backend (DSMS 5.1) converts
it to the form the web UI displays."""

from types import SimpleNamespace
from unittest import mock
from urllib.parse import urljoin
from uuid import uuid4

import pytest
import responses

SCHEMA_ID = "dataset/timeseries/CSVW"
OOLD_DOC = {"type": ["dcat:Dataset"], "label": "Example dataset"}
KTYPE = SimpleNamespace(
    spec=SimpleNamespace(
        resolved_semantic_schemas=[
            SimpleNamespace(id=SCHEMA_ID, url="https://example.org/CSVW")
        ],
        semantic_schemas=None,
    )
)


@responses.activate
def test_populate_schema_stores_the_oold_document(custom_address):
    from dsms.core.dsms import DSMS
    from dsms.knowledge.kitem import KItem

    with pytest.warns(UserWarning, match="No authentication details"):
        DSMS(host_url=custom_address)
    kitem_id = str(uuid4())
    responses.add(
        responses.GET,
        urljoin(custom_address, f"api/knowledge/data/{kitem_id}"),
        status=404,
    )
    kitem = KItem(id=kitem_id, name="example", ktype_id="dataset")

    with mock.patch.object(DSMS, "get_ktype", return_value=KTYPE), mock.patch(
        "dsms.knowledge.semantics.schema_to_oold", return_value=OOLD_DOC
    ) as to_oold:
        kitem.populate_schema(SCHEMA_ID, {"dataset_name": "example"})

    to_oold.assert_called_once_with(
        "https://example.org/CSVW",
        {"dataset_name": "example"},
        dsms=kitem.dsms,
    )
    assert kitem.semantic_schema_data[0].content == OOLD_DOC


def test_schema_to_webform_is_deprecated():
    from dsms.knowledge import semantics

    with mock.patch.object(
        semantics.requests, "get", side_effect=RuntimeError("no network")
    ), pytest.warns(DeprecationWarning, match="schema_to_oold"):
        with pytest.raises(RuntimeError):
            semantics.schema_to_webform("https://example.org/CSVW", {})
