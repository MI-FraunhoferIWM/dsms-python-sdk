"""Core utils of the DSMS core"""

import json
import logging
import re
import warnings
from importlib import import_module
from typing import TYPE_CHECKING
from urllib.parse import urljoin
from uuid import UUID

import requests
from requests import Response

from dsms.core.logging import handler  # isort:skip

if TYPE_CHECKING:
    from typing import Any, Callable

    from dsms import DSMS

logger = logging.getLogger(__name__)
logger.addHandler(handler)
logger.propagate = False


def _kitem_id2uri(dsms: "DSMS", kitem_id: UUID) -> str:
    "Convert a kitem id in the DSMS to the full resolvable URI"
    return urljoin(str(dsms.config.host_url), str(kitem_id))


def _uri2kitem_idi(dsms: "DSMS", uri: str) -> str:
    "Extract the kitem id from an URI of the DSMS"

    return uri.replace(f"{dsms.config.host_url}/", "").split("/")[0]


def _ping_backend(dsms: "DSMS") -> Response:
    """General check if the remote DSMS instance is up and running"""
    return _perform_request(dsms, "api/knowledge/docs", "get")


def _perform_request(
    dsms: "DSMS",
    route: str,
    method: str,
    retry=True,
    headers=None,
    **kwargs: "Any",
) -> Response:
    """Perform a general request for a certain route and with a certain method.
    Kwargs are general arguments which can be passed to the `requests.request`-function.
    """

    response = requests.request(
        method,
        url=urljoin(str(dsms.config.host_url), route),
        headers=headers or dsms.headers,
        timeout=dsms.config.request_timeout,
        verify=dsms.config.ssl_verify,
        **kwargs,
    )
    response.encoding = dsms.config.encoding
    try:
        debug_text = json.dumps(response.json(), indent=2)
    except Exception:
        debug_text = response.text
    logger.debug("Received the follow response from route `%s`:", route)
    logger.debug(debug_text)
    if (
        response.status_code == 401
        and retry
        and not dsms.config.can_reauthenticate
    ):
        warnings.warn(
            "DSMS rejected the access token (401). If it has expired, "
            "set a new one with `dsms.set_token(...)`."
        )
    elif (
        response.status_code == 401
        and dsms.config.enable_auto_reauth
        and retry
    ):
        logger.info("Token expired. Will re-authenticate.")
        dsms.config = dsms.config.model_validate(dsms.config)
        response = _perform_request(
            dsms, route, method, retry=False, headers=None, **kwargs
        )
    else:
        logger.debug(
            "Reauthentication skipped. Either not needed or not enabled."
        )
    return response


def _error_text(response: Response) -> str:
    """Readable text of an error response. FastAPI sends a string, or for
    invalid input a list such as
    `[{"loc": ["body", "name"], "msg": "Value error, needs a capital letter"}]`,
    which becomes `name: needs a capital letter`."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return response.text
    if isinstance(detail, str) and detail:
        return detail
    if isinstance(detail, list) and detail:
        problems = []
        for problem in detail:
            if not isinstance(problem, dict):
                problems.append(str(problem))
                continue
            field = ".".join(
                str(part) for part in problem.get("loc", []) if part != "body"
            )
            message = str(problem.get("msg", "")).removeprefix("Value error, ")
            problems.append(f"{field}: {message}" if field else message)
        return "; ".join(problems)
    return response.text


def _snake_to_camel(snake_str: str, first_upper=False) -> str:
    """Convert a snare-cases string to a camel-cased string.
    Optionally, the first letter can be lowered."""
    camel = "".join(x.title() for x in snake_str.split("_"))
    if first_upper:
        camel = camel[0].upper() + camel[1:]
    else:
        camel = camel[0].lower() + camel[1:]
    return camel


def _name_to_camel(input_string):
    """Remove special characters and make a CamelCased-str"""
    words = re.findall(r"\w+", input_string)
    camel_case_words = [word.title() for word in words]
    camel_case_string = "".join(camel_case_words)
    return camel_case_string


def get_callable(module: str) -> "Callable":
    """Get callable from import-specification"""
    module, classname = module.strip().split(":")
    return getattr(import_module(module), classname)
