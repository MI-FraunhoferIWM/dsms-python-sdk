"""Which identity a client uses when several kinds of credentials exist.

A token passed explicitly wins over credentials from the environment, e.g.
the KEYCLOAK_CLIENT_ID/SECRET of the service account of a DSMS service.
"""

import warnings
from urllib.parse import urljoin

import pytest
import responses

SERVICE_ACCOUNT_ENV = {
    "KEYCLOAK_CLIENT_ID": "shieldapi",
    "KEYCLOAK_CLIENT_SECRET": "service-secret",
}


@pytest.fixture
def service_account_env(monkeypatch):
    for key, value in SERVICE_ACCOUNT_ENV.items():
        monkeypatch.setenv(key, value)


@pytest.fixture
def service_account_token(custom_address):
    responses.add(
        responses.POST,
        urljoin(
            custom_address, "/auth/realms/dsms/protocol/openid-connect/token"
        ),
        json={"access_token": "service-account-token"},
    )


def test_a_passed_token_wins_over_credentials_from_the_environment(
    service_account_env, monkeypatch, custom_address
):
    from dsms.core.configuration import Configuration

    monkeypatch.setenv("DSMS_USERNAME", "someone")
    monkeypatch.setenv("DSMS_PASSWORD", "secret")

    config = Configuration(
        host_url=custom_address, token="user-token", ping=False
    )

    assert config.token.get_secret_value() == "Bearer user-token"
    assert not config.uses_service_account
    assert config.username is None


@responses.activate
def test_the_service_account_from_the_environment_is_used_without_a_token(
    service_account_env, service_account_token, custom_address
):
    from dsms.core.configuration import Configuration

    config = Configuration(host_url=custom_address, ping=False)

    assert config.token.get_secret_value() == "Bearer service-account-token"
    assert config.uses_service_account


@responses.activate
def test_credentials_passed_with_a_token_keep_their_priority(
    service_account_token, custom_address
):
    from dsms.core.configuration import Configuration

    config = Configuration(
        host_url=custom_address,
        token="user-token",
        DSMS_CLIENT_ID="shieldapi",
        DSMS_CLIENT_SECRET="service-secret",
        ping=False,
    )

    assert config.token.get_secret_value() == "Bearer service-account-token"


@responses.activate
def test_creating_a_kitem_as_service_account_warns(
    service_account_env,
    service_account_token,
    custom_address,
    get_mock_kitem_ids,
):
    from dsms import DSMS, KItem
    from dsms.knowledge.utils import _create_new_kitem

    responses.add(
        responses.POST,
        urljoin(custom_address, "api/knowledge/kitems"),
        json={},
    )
    dsms = DSMS(host_url=custom_address)
    kitem = KItem(
        id=get_mock_kitem_ids[0],
        name="foo123",
        ktype_id=dsms.ktypes.Organization,
    )

    with pytest.warns(UserWarning, match="service account will own"):
        _create_new_kitem(kitem)


@responses.activate
def test_creating_a_kitem_as_a_person_does_not_warn(
    custom_address, get_mock_kitem_ids
):
    from dsms import DSMS, KItem
    from dsms.knowledge.utils import _create_new_kitem

    responses.add(
        responses.POST,
        urljoin(custom_address, "api/knowledge/kitems"),
        json={},
    )
    dsms = DSMS(host_url=custom_address, token="user-token")
    kitem = KItem(
        id=get_mock_kitem_ids[0],
        name="foo123",
        ktype_id=dsms.ktypes.Organization,
    )

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _create_new_kitem(kitem)


@responses.activate
def test_service_account_credentials_can_be_passed_by_field_name(
    service_account_token, custom_address
):
    from dsms import DSMS

    dsms = DSMS(
        host_url=custom_address,
        client_id="shieldapi",
        client_secret="service-secret",
        realm="dsms",
        ping=False,
        auto_fetch_ktypes=False,
    )

    assert dsms.config.uses_service_account
    assert (
        dsms.config.token.get_secret_value() == "Bearer service-account-token"
    )


@responses.activate
def test_credentials_passed_by_field_name_with_a_token_keep_their_priority(
    service_account_env, service_account_token, custom_address
):
    from dsms.core.configuration import Configuration

    config = Configuration(
        host_url=custom_address,
        token="user-token",
        client_id="shieldapi",
        client_secret="service-secret",
        ping=False,
    )

    assert config.token.get_secret_value() == "Bearer service-account-token"
