"""Several clients in one process, e.g. one per user token in a service.

Each client keeps its own KItems and KTypes, and SDK objects keep using the
client they were loaded with, also for lazy loads and in parallel threads.
"""

import copy
import json
import re
import threading

import pytest
import responses

from dsms import DSMS, KItem
from dsms.core.session import Session, active_dsms
from dsms.knowledge.ktype import KType
from dsms.knowledge.properties.attachments import Attachment

KITEM_ID = "78dfd0c7-0348-412c-8eb6-c91a4d340477"
HOST_A = "https://instance-a.example.org/"
HOST_B = "https://instance-b.example.org/"


def kitem_json(host):
    return {
        "id": KITEM_ID,
        "name": f"specimen on {host}",
        "ktype_id": "dataset",
        "slug": "specimen-78dfd0c7",
        "attachments": [{"name": "data.csv"}],
    }


@pytest.fixture
def calls():
    """Register a backend for both hosts and record host and token of
    every request."""
    recorded = []

    def respond(request):
        host = request.url.split("/api/")[0] + "/"
        recorded.append((host, request.headers.get("Authorization")))
        path = request.url.split("/api/")[1]
        if path.startswith("knowledge/kitems/"):
            return 200, {}, json.dumps(kitem_json(host))
        if path.startswith("knowledge/attachments/"):
            return 200, {}, f"content from {host}"
        if path.startswith("knowledge/data/"):
            return 404, {}, "no dataframe"
        return 404, {}, "not mocked"

    for host in (HOST_A, HOST_B):
        responses.add_callback(
            responses.GET, re.compile(re.escape(host) + "api/.*"), respond
        )
    return recorded


def client(host, token):
    dsms = DSMS(
        host_url=host,
        token=f"Bearer {token}",
        ping=False,
        auto_fetch_ktypes=False,
    )
    dsms.session.ktypes["dataset"] = KType(id="dataset", name="Dataset")
    return dsms


def test_each_client_has_its_own_session():
    a = client(HOST_A, "token-a")
    b = client(HOST_B, "token-b")

    assert a.session is not b.session
    assert a.session.kitems is not b.session.kitems
    assert a.buffers is not b.buffers


@responses.activate
def test_a_kitem_loaded_by_one_client_is_not_returned_to_another(calls):
    a = client(HOST_A, "token-a")
    b = client(HOST_B, "token-b")

    kitem_a = a[KITEM_ID]
    kitem_b = b[KITEM_ID]

    assert kitem_a is not kitem_b
    assert kitem_a.dsms is a
    assert kitem_b.dsms is b
    assert kitem_b.name == f"specimen on {HOST_B}"
    assert (HOST_B, "Bearer token-b") in calls


@responses.activate
def test_lazy_loads_use_the_client_of_the_object(calls):
    a = client(HOST_A, "token-a")
    kitem = a[KITEM_ID]
    client(HOST_B, "token-b")  # created later, so it is the active one now

    calls.clear()
    content = kitem.attachments[0].download()

    assert content == f"content from {HOST_A}"
    assert calls == [(HOST_A, "Bearer token-a")]


@responses.activate
def test_validation_on_assignment_uses_the_client_of_the_object(calls):
    a = client(HOST_A, "token-a")
    kitem = a[KITEM_ID]
    client(HOST_B, "token-b")

    calls.clear()
    kitem.dataframe = None  # the validator asks the backend for a dataframe

    assert calls == [(HOST_A, "Bearer token-a")]


@responses.activate
def test_new_kitems_use_the_given_or_the_last_created_client(calls):
    a = client(HOST_A, "token-a")
    b = client(HOST_B, "token-b")

    given = KItem(name="given client", ktype_id="dataset", dsms=a)
    default = KItem(name="last created client", ktype_id="dataset")

    assert given.dsms is a
    assert default.dsms is b
    assert active_dsms() is b


@responses.activate
def test_one_client_works_as_before(calls):
    dsms = client(HOST_A, "token-a")

    kitem = KItem(name="notebook kitem", ktype_id="dataset")

    assert kitem.dsms is dsms
    assert dsms.session.kitems[str(kitem.id)] is kitem


@responses.activate
def test_adding_an_object_to_a_client_binds_it_to_that_client(calls):
    a = client(HOST_A, "token-a")
    b = client(HOST_B, "token-b")
    kitem = KItem(name="moved kitem", ktype_id="dataset", dsms=a)

    b.add(kitem)

    assert kitem.dsms is b
    assert b.buffers.added[str(kitem.id)] is kitem
    assert not a.buffers.added


@responses.activate
def test_parallel_threads_keep_their_tokens(calls):
    rounds = 20
    barrier = threading.Barrier(4)
    errors = []

    def work(host, token):
        try:
            barrier.wait()
            for _ in range(rounds):
                dsms = client(host, token)
                kitem = dsms[KITEM_ID]
                assert kitem.dsms is dsms
                assert kitem.attachments[0].download() == (
                    f"content from {host}"
                )
        except Exception as error:  # pylint: disable=broad-except
            errors.append(error)

    threads = [
        threading.Thread(target=work, args=(host, token))
        for host, token in [
            (HOST_A, "token-a"),
            (HOST_B, "token-b"),
            (HOST_A, "token-a"),
            (HOST_B, "token-b"),
        ]
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert len(calls) == 4 * rounds * 3
    expected = {HOST_A: "Bearer token-a", HOST_B: "Bearer token-b"}
    assert all(token == expected[host] for host, token in calls)


def test_class_level_session_access_is_deprecated():
    client(HOST_A, "token-a")
    b = client(HOST_B, "token-b")

    with pytest.warns(DeprecationWarning, match="Session.dsms"):
        assert Session.dsms is b
    with pytest.warns(DeprecationWarning, match="Session.ktypes"):
        assert Session.ktypes is b.session.ktypes


def test_setting_the_class_level_client_still_works():
    a = client(HOST_A, "token-a")
    client(HOST_B, "token-b")

    with pytest.warns(DeprecationWarning, match="Setting `Session.dsms`"):
        Session.dsms = a

    assert active_dsms() is a


@responses.activate
def test_copies_and_comparisons_ignore_the_client(calls):
    a = client(HOST_A, "token-a")
    b = client(HOST_B, "token-b")
    kitem = KItem(name="copied kitem", ktype_id="dataset", dsms=a)

    copied = copy.deepcopy(kitem)

    assert copied.dsms is a
    attachment_a = Attachment(name="data.csv")
    attachment_a._bind(a)  # pylint: disable=protected-access
    attachment_b = Attachment(name="data.csv")
    attachment_b._bind(b)  # pylint: disable=protected-access
    assert attachment_a == attachment_b


@responses.activate
def test_a_new_token_is_used_by_the_objects_of_the_client(calls):
    dsms = client(HOST_A, "token-a")
    kitem = dsms[KITEM_ID]

    dsms.set_token("renewed-token-a")
    calls.clear()
    kitem.attachments[0].download()

    assert calls == [(HOST_A, "Bearer renewed-token-a")]


@responses.activate
def test_a_rejected_token_asks_for_a_new_one():
    responses.add(
        responses.GET, HOST_A + "api/knowledge/kitems/" + KITEM_ID, status=401
    )
    dsms = client(HOST_A, "expired-token")

    with pytest.warns(UserWarning, match="set_token"):
        with pytest.raises(Exception):
            dsms[KITEM_ID]

    assert len(responses.calls) == 1
