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


SCHEMA_FILE = "https://gitlab.example.org/group/schemas/-/raw/main/x/specs/schema.oold.yaml"


def _client(custom_address):
    """Inside @responses.activate: DSMS() checks the (mocked) host."""
    from dsms.core.dsms import DSMS

    with pytest.warns(UserWarning, match="No authentication details"):
        return DSMS(host_url=custom_address)


def _route(custom_address):
    return urljoin(
        custom_address, "api/knowledge-type/git-sources/schema-file"
    )


@responses.activate
def test_schema_file_is_read_through_dsms(custom_address):
    from dsms.knowledge.semantics import _get_schema_file

    dsms_client = _client(custom_address)
    responses.add(responses.GET, _route(custom_address), body="a: 1")

    assert _get_schema_file(SCHEMA_FILE, dsms_client) == "a: 1"
    assert responses.calls[-1].request.params == {"url": SCHEMA_FILE}


@responses.activate
@pytest.mark.parametrize(
    "status, detail",
    [
        (404, "Git source not found"),  # DSMS with /git-sources/{id} only
        (404, "Not Found"),  # DSMS without the git-sources router
        (403, "Not authenticated"),
        (
            400,
            "The URL is not a file of a registered schema source or of GitHub",
        ),
        (502, "'schemas' could not be reached"),
    ],
)
def test_schema_file_is_fetched_directly_when_dsms_cannot_serve_it(
    custom_address, status, detail
):
    from dsms.knowledge.semantics import _get_schema_file

    dsms_client = _client(custom_address)
    responses.add(
        responses.GET,
        _route(custom_address),
        json={"detail": detail},
        status=status,
    )
    responses.add(responses.GET, SCHEMA_FILE, body="a: 1")

    assert (
        _get_schema_file(SCHEMA_FILE, dsms_client, missing_ok=True) == "a: 1"
    )


@responses.activate
def test_schema_file_is_fetched_directly_when_dsms_is_unreachable(
    custom_address,
):
    import requests

    from dsms.knowledge.semantics import _get_schema_file

    dsms_client = _client(custom_address)
    responses.add(
        responses.GET,
        _route(custom_address),
        body=requests.ConnectionError("unreachable"),
    )
    responses.add(responses.GET, SCHEMA_FILE, body="a: 1")

    assert _get_schema_file(SCHEMA_FILE, dsms_client) == "a: 1"


@responses.activate
def test_file_missing_in_dsms(custom_address):
    import requests

    from dsms.knowledge.semantics import _get_schema_file

    dsms_client = _client(custom_address)
    detail = (
        "File not found in 'group/schemas', or the repository is not public"
    )
    responses.add(
        responses.GET,
        _route(custom_address),
        json={"detail": detail},
        status=404,
    )

    assert _get_schema_file(SCHEMA_FILE, dsms_client, missing_ok=True) is None
    with pytest.raises(requests.HTTPError, match="repository is not public"):
        _get_schema_file(SCHEMA_FILE, dsms_client)
    # No direct fetch: DSMS already tried the repository
    assert all(
        c.request.url.startswith(custom_address) for c in responses.calls
    )


@responses.activate
def test_failed_direct_fetch_reports_why_dsms_failed(custom_address):
    import requests

    from dsms.knowledge.semantics import _get_schema_file

    dsms_client = _client(custom_address)
    responses.add(
        responses.GET,
        _route(custom_address),
        json={"detail": "The schema source 'schemas' refused access"},
        status=502,
    )
    responses.add(responses.GET, SCHEMA_FILE, status=403)

    with pytest.raises(requests.HTTPError, match="refused access"):
        _get_schema_file(SCHEMA_FILE, dsms_client)


@responses.activate
def test_login_page_is_not_taken_for_the_schema_file():
    import requests

    from dsms.knowledge.semantics import _get_schema_file

    responses.add(
        responses.GET,
        SCHEMA_FILE,
        body="<!DOCTYPE html><html>Sign in</html>",
        content_type="text/html",
    )

    with pytest.raises(requests.HTTPError, match="web page"):
        _get_schema_file(SCHEMA_FILE)


# -- DSMS.get_schema_file: the public way to read a schema file ---------------

GITHUB_SCHEMA = (
    "https://github.com/org/schemas/blob/v1/x/specs/schema.oold.yaml"
)


@responses.activate
def test_get_schema_file_reads_through_dsms(custom_address):
    dsms_client = _client(custom_address)
    responses.add(responses.GET, _route(custom_address), body="a: 1")

    assert dsms_client.get_schema_file(GITHUB_SCHEMA) == "a: 1"
    assert responses.calls[-1].request.params == {"url": GITHUB_SCHEMA}


@responses.activate
@pytest.mark.parametrize(
    "url, expected",
    [
        (
            GITHUB_SCHEMA,
            "https://github.com/org/schemas/blob/v1/x/specs/schema.simplified.json",
        ),
        (
            SCHEMA_FILE,
            "https://gitlab.example.org/group/schemas/-/raw/main/x/specs/schema.simplified.json",
        ),
        (
            "https://github.com/org/schemas/blob/v1/x/specs/",
            "https://github.com/org/schemas/blob/v1/x/specs/schema.simplified.json",
        ),
        (
            "https://github.com/org/schemas/blob/v1/x",
            "https://github.com/org/schemas/blob/v1/x/specs/schema.simplified.json",
        ),
    ],
    ids=["github-blob", "gitlab-raw", "specs-folder", "schema-folder"],
)
def test_get_schema_file_reads_another_file_of_the_folder(
    custom_address, url, expected
):
    dsms_client = _client(custom_address)
    responses.add(responses.GET, _route(custom_address), body="{}")

    assert dsms_client.get_schema_file(url, "schema.simplified.json") == "{}"
    assert responses.calls[-1].request.params == {"url": expected}


@pytest.mark.parametrize("file_name", ["", "../secret.yaml", "a/b.json", ".."])
def test_get_schema_file_takes_only_a_file_name(file_name):
    from dsms.knowledge.semantics import _specs_file_url

    with pytest.raises(ValueError, match="Not a file name"):
        _specs_file_url(GITHUB_SCHEMA, file_name)


@responses.activate
def test_get_schema_file_reports_a_missing_file(custom_address):
    import requests

    dsms_client = _client(custom_address)
    responses.add(
        responses.GET,
        _route(custom_address),
        json={"detail": "File not found in the schema source"},
        status=404,
    )

    with pytest.raises(requests.HTTPError, match="File not found"):
        dsms_client.get_schema_file(GITHUB_SCHEMA, "missing.json")
