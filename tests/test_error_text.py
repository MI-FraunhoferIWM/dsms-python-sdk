"""Errors from the DSMS services read as sentences, not as JSON."""

import json

import pytest
from requests import Response

from dsms.core.utils import _error_text


def _response(body, status=422):
    response = Response()
    response.status_code = status
    response._content = (  # pylint: disable=protected-access
        body if isinstance(body, bytes) else json.dumps(body).encode()
    )
    return response


@pytest.mark.parametrize(
    "body, text",
    [
        (
            {"detail": "Name: needs a capital letter"},
            "Name: needs a capital letter",
        ),
        (
            {
                "detail": [
                    {
                        "type": "value_error",
                        "loc": ["body", "name"],
                        "msg": "Value error, needs a capital letter, e.g. 'Test'",
                    }
                ]
            },
            "name: needs a capital letter, e.g. 'Test'",
        ),
        (
            {
                "detail": [
                    {"loc": ["body", "id"], "msg": "Field required"},
                    {"loc": ["body", "name"], "msg": "Field required"},
                ]
            },
            "id: Field required; name: Field required",
        ),
        (b"Bad gateway", "Bad gateway"),
    ],
)
def test_error_text(body, text):
    assert _error_text(_response(body)) == text
