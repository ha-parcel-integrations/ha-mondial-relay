"""Tests for the Mondial Relay config and options flow."""

from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from homeassistant.config_entries import SOURCE_USER
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mondial_relay.account.api import (
    MondialRelayApiError,
    MondialRelayAuthError,
    MondialRelaySigningRejectedError,
)
from custom_components.mondial_relay.account.oauth import MondialRelayOAuthAuthError
from custom_components.mondial_relay.config_flow import MondialRelayConfigFlow
from custom_components.mondial_relay.const import (
    CONF_ACCOUNT_SUBJECT,
    CONF_ACCOUNT_TYPE,
    CONF_COUNTRY,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_DEVICE_UID,
    CONF_INCLUDE_HISTORY,
    CONF_MARKET,
    CONF_PARCELS,
    CONF_POSTAL_CODE,
    CONF_REFRESH_TOKEN,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    DOMAIN,
    SOURCE_TRACKING,
)

OAUTH_CLASS = "custom_components.mondial_relay.config_flow.MondialRelayOAuthSession"
CLIENT_CLASS = "custom_components.mondial_relay.config_flow.MondialRelayApiClient"
SUBJECT_FN = "custom_components.mondial_relay.config_flow.decode_id_token_subject"

AUTHORIZE_URL = "https://account.inpost-group.com/oauth2/authorize?..."
STATE = "state-1"
VALID_CALLBACK = f"https://account.inpost-group.com/callback?code=abc123&state={STATE}"
WRONG_STATE_CALLBACK = (
    "https://account.inpost-group.com/callback?code=abc123&state=other"
)
NO_CODE_CALLBACK = f"https://account.inpost-group.com/callback?state={STATE}"
WRONG_HOST_CALLBACK = f"https://evil.example.com/callback?code=abc123&state={STATE}"


def _fake_oauth(*, exchange_side_effect=None) -> MagicMock:
    session = MagicMock()
    session.build_authorization_url = MagicMock(
        return_value=(AUTHORIZE_URL, "verifier", STATE)
    )
    session.async_exchange_code = AsyncMock(side_effect=exchange_side_effect)
    session.refresh_token = "refresh-token-1"
    session.id_token = "header.payload.sig"
    return session


async def _start(hass, country: str = "fr"):
    """Pick the account branch and answer its country step, landing on ``sign_in``."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "account"}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_COUNTRY: country}
    )


USER_INFO = {"guid": "g-1", "userType": "PARTICULAR", "phone": {"valid": True}}


def _fake_client(
    *, validate_side_effect=None, user_info_side_effect=None, user_info=None
) -> MagicMock:
    client = MagicMock()
    client.async_get_user_info = AsyncMock(
        return_value=user_info if user_info is not None else USER_INFO,
        side_effect=user_info_side_effect,
    )
    client.async_validate_parcel_access = AsyncMock(side_effect=validate_side_effect)
    return client


def _entry(subject: str = "subject-1") -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Mondial Relay",
        unique_id=subject,
        data={
            CONF_REFRESH_TOKEN: "refresh-token-1",
            CONF_ACCOUNT_SUBJECT: subject,
            CONF_DEVICE_UID: "device-1",
        },
        options={
            CONF_DELIVERED_FILTER_TYPE: "days",
            CONF_DELIVERED_FILTER_AMOUNT: 7,
            CONF_INCLUDE_HISTORY: False,
        },
    )


# ---------------------------------------------------------------------------
# user step
# ---------------------------------------------------------------------------


async def test_user_flow_starts_with_a_menu_of_both_kinds_of_hub(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] == "menu"
    assert result["step_id"] == "user"
    assert result["menu_options"] == ["account", "tracking"]


async def test_account_branch_asks_for_the_country_first(hass):
    """The sign-in link cannot be built before the market is known."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "account"}
    )
    assert result["type"] == "form"
    assert result["step_id"] == "account"


async def test_user_flow_shows_authorize_url(hass):
    oauth = _fake_oauth()
    with patch(OAUTH_CLASS, return_value=oauth):
        result = await _start(hass, country="be")
    assert result["step_id"] == "sign_in"
    assert AUTHORIZE_URL in result["description_placeholders"]["authorize_url"]
    # The prerequisite sign-in has to point at the chosen market's own site.
    assert (
        result["description_placeholders"]["website_url"]
        == "https://www.mondialrelay.be"
    )
    # The chosen market reaches the URL builder — without it the identity
    # provider serves the Polish-only InPost sign-up.
    assert oauth.build_authorization_url.call_args.kwargs["market"] == "BE"


async def test_user_flow_creates_entry(hass):
    with (
        patch(OAUTH_CLASS, return_value=_fake_oauth()),
        patch(CLIENT_CLASS, return_value=_fake_client()),
        patch(SUBJECT_FN, return_value="subject-1"),
    ):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )

    assert result["type"] == "create_entry"
    assert result["title"] == "Mondial Relay"
    assert result["data"][CONF_REFRESH_TOKEN] == "refresh-token-1"
    assert result["data"][CONF_ACCOUNT_SUBJECT] == "subject-1"
    assert result["data"][CONF_DEVICE_UID]
    assert result["data"][CONF_MARKET] == "FR"


async def test_user_flow_rejects_wrong_state(hass):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"callback_url": WRONG_STATE_CALLBACK}
    )
    assert result["errors"] == {"base": "invalid_redirect"}


async def test_user_flow_rejects_missing_code(hass):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"callback_url": NO_CODE_CALLBACK}
    )
    assert result["errors"] == {"base": "invalid_redirect"}


async def test_user_flow_rejects_wrong_host(hass):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"callback_url": WRONG_HOST_CALLBACK}
    )
    assert result["errors"] == {"base": "invalid_redirect"}


async def test_user_flow_surfaces_exchange_auth_error(hass):
    with patch(
        OAUTH_CLASS,
        return_value=_fake_oauth(
            exchange_side_effect=MondialRelayOAuthAuthError("rejected")
        ),
    ):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_flow_surfaces_exchange_connection_error(hass):
    with patch(
        OAUTH_CLASS,
        return_value=_fake_oauth(exchange_side_effect=aiohttp.ClientError("boom")),
    ):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize(
    ("user_info_error", "expected"),
    [
        # The backend refused the session it had just issued. Not
        # invalid_auth: the sign-in itself worked.
        (MondialRelayAuthError("HTTP 401"), "account_rejected"),
        (MondialRelaySigningRejectedError("HTTP 403"), "cannot_connect"),
        (MondialRelayApiError("HTTP 500"), "cannot_connect"),
        (aiohttp.ClientError("boom"), "cannot_connect"),
    ],
)
async def test_user_flow_surfaces_user_info_errors(hass, user_info_error, expected):
    with (
        patch(OAUTH_CLASS, return_value=_fake_oauth()),
        patch(
            CLIENT_CLASS,
            return_value=_fake_client(user_info_side_effect=user_info_error),
        ),
    ):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )
    assert result["errors"] == {"base": expected}


@pytest.mark.parametrize(
    ("validate_error", "expected"),
    [
        # Distinct from account_rejected: user-infos handed over a record, so
        # the account is fine and only its parcel feed refused.
        (MondialRelayAuthError("HTTP 401"), "parcels_unavailable"),
        (MondialRelaySigningRejectedError("HTTP 403"), "cannot_connect"),
        (MondialRelayApiError("HTTP 500"), "cannot_connect"),
        (aiohttp.ClientError("boom"), "cannot_connect"),
    ],
)
async def test_user_flow_surfaces_parcel_access_errors(hass, validate_error, expected):
    with (
        patch(OAUTH_CLASS, return_value=_fake_oauth()),
        patch(
            CLIENT_CLASS, return_value=_fake_client(validate_side_effect=validate_error)
        ),
    ):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )
    assert result["errors"] == {"base": expected}


async def test_unconfirmed_phone_explains_a_refused_parcel_list(hass):
    """The flag is the reason for a 401, reported instead of the generic one."""
    client = _fake_client(
        user_info={"phone": {"valid": False}},
        validate_side_effect=MondialRelayAuthError("HTTP 401"),
    )
    with (
        patch(OAUTH_CLASS, return_value=_fake_oauth()),
        patch(CLIENT_CLASS, return_value=client),
    ):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )
    assert result["errors"] == {"base": "phone_not_confirmed"}


async def test_unconfirmed_phone_alone_does_not_block_setup(hass):
    """Requiring a confirmed number is an inference, so it is never a gate."""
    with (
        patch(OAUTH_CLASS, return_value=_fake_oauth()),
        patch(
            CLIENT_CLASS,
            return_value=_fake_client(user_info={"phone": {"valid": False}}),
        ),
        patch(SUBJECT_FN, return_value="subject-1"),
    ):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )
    assert result["type"] == "create_entry"


async def test_user_flow_stores_the_account_type(hass):
    """Kept so a bug report says which kind of account it came from."""
    with (
        patch(OAUTH_CLASS, return_value=_fake_oauth()),
        patch(CLIENT_CLASS, return_value=_fake_client(user_info={"userType": "PRO"})),
        patch(SUBJECT_FN, return_value="subject-1"),
    ):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )
    assert result["data"][CONF_ACCOUNT_TYPE] == "PRO"


async def test_country_step_rebuilds_the_link_when_the_answer_changes(hass):
    """A link built for the previous answer points at the wrong market."""
    flow = MondialRelayConfigFlow()
    flow.hass = hass
    flow.flow_id = "flow-1"
    flow.handler = DOMAIN
    oauth = _fake_oauth()
    with patch(OAUTH_CLASS, return_value=oauth):
        await flow.async_step_account({CONF_COUNTRY: "fr"})
        await flow.async_step_account({CONF_COUNTRY: "be"})
    markets = [
        call.kwargs["market"] for call in oauth.build_authorization_url.call_args_list
    ]
    assert markets == ["FR", "BE"]


async def test_user_flow_aborts_on_duplicate_account(hass):
    _entry().add_to_hass(hass)

    with (
        patch(OAUTH_CLASS, return_value=_fake_oauth()),
        patch(CLIENT_CLASS, return_value=_fake_client()),
        patch(SUBJECT_FN, return_value="subject-1"),
    ):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )

    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


# ---------------------------------------------------------------------------
# reauth
# ---------------------------------------------------------------------------


async def test_reauth_updates_the_refresh_token(hass):
    entry = _entry()
    entry.add_to_hass(hass)

    with (
        patch(OAUTH_CLASS, return_value=_fake_oauth()),
        patch(CLIENT_CLASS, return_value=_fake_client()),
        patch(SUBJECT_FN, return_value="subject-1"),
    ):
        result = await entry.start_reauth_flow(hass)
        assert result["step_id"] == "reauth_confirm"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )
        await hass.async_block_till_done()

    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_REFRESH_TOKEN] == "refresh-token-1"
    # The device id must never change on reauth.
    assert entry.data[CONF_DEVICE_UID] == "device-1"


async def test_reauth_rejects_a_different_account(hass):
    """Signing in as another account must not silently rebind this entry."""
    entry = _entry(subject="subject-1")
    entry.add_to_hass(hass)

    with (
        patch(OAUTH_CLASS, return_value=_fake_oauth()),
        patch(CLIENT_CLASS, return_value=_fake_client()),
        patch(SUBJECT_FN, return_value="subject-2"),
    ):
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )

    assert result["type"] == "abort"
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_ACCOUNT_SUBJECT] == "subject-1"


async def test_reauth_surfaces_invalid_credentials(hass):
    entry = _entry()
    entry.add_to_hass(hass)

    with patch(
        OAUTH_CLASS,
        return_value=_fake_oauth(
            exchange_side_effect=MondialRelayOAuthAuthError("rejected")
        ),
    ):
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": VALID_CALLBACK}
        )

    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_auth"}


# ---------------------------------------------------------------------------
# options
# ---------------------------------------------------------------------------


async def test_options_flow_saves_and_reloads(hass):
    entry = _entry()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"

    seen = []
    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        side_effect=lambda entry_id: seen.append(dict(entry.options)),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "delivered": {
                    CONF_DELIVERED_FILTER_TYPE: "parcels",
                    CONF_DELIVERED_FILTER_AMOUNT: 5,
                },
                "history": {CONF_INCLUDE_HISTORY: True},
            },
        )

    assert result["type"] == "create_entry"
    assert result["data"] == {
        CONF_DELIVERED_FILTER_TYPE: "parcels",
        CONF_DELIVERED_FILTER_AMOUNT: 5,
        CONF_INCLUDE_HISTORY: True,
    }
    # The reload must see the saved options, not the ones from before the form.
    assert seen == [result["data"]]


async def test_account_options_show_the_sectioned_form_not_the_parcel_menu(hass):
    entry = _entry()
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"
    assert set(result["data_schema"].schema) == {"delivered", "history"}


# ---------------------------------------------------------------------------
# tracking hubs
# ---------------------------------------------------------------------------


async def _start_tracking(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "tracking"}
    )


async def test_tracking_step_asks_only_for_the_postcode(hass):
    result = await _start_tracking(hass)
    assert result["type"] == "form"
    assert result["step_id"] == "tracking"
    assert set(result["data_schema"].schema) == {CONF_POSTAL_CODE}


async def test_tracking_step_stores_the_postcode_stripped_but_verbatim(hass):
    with patch(CLIENT_CLASS) as account_client, patch(OAUTH_CLASS) as oauth:
        result = await _start_tracking(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_POSTAL_CODE: " 1234 ab "}
        )
    # Setting a tracking hub up makes no network call.
    account_client.assert_not_called()
    oauth.assert_not_called()

    assert result["type"] == "create_entry"
    assert result["title"] == "Mondial Relay (1234 ab)"
    assert result["data"] == {CONF_SOURCE: SOURCE_TRACKING}
    assert result["options"][CONF_POSTAL_CODE] == "1234 ab"
    assert result["options"][CONF_PARCELS] == []
    assert result["result"].unique_id == "tracking:1234 ab"


async def test_tracking_step_refuses_an_empty_postcode(hass):
    result = await _start_tracking(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_POSTAL_CODE: "   "}
    )
    assert result["type"] == "form"
    assert result["errors"] == {CONF_POSTAL_CODE: "invalid_postcode"}


async def test_tracking_step_aborts_on_a_duplicate_postcode(hass):
    _tracking_entry().add_to_hass(hass)
    result = await _start_tracking(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_POSTAL_CODE: "1000"}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


def _tracking_entry(codes=()) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Mondial Relay (1000)",
        unique_id="tracking:1000",
        data={CONF_SOURCE: SOURCE_TRACKING},
        options={
            CONF_POSTAL_CODE: "1000",
            CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in codes],
            CONF_DELIVERED_FILTER_TYPE: "days",
            CONF_DELIVERED_FILTER_AMOUNT: 7,
            CONF_INCLUDE_HISTORY: False,
        },
    )


async def test_tracking_options_offer_parcels_and_settings_only(hass):
    entry = _tracking_entry()
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "menu"
    assert result["menu_options"] == ["parcels", "settings"]


async def test_tracking_options_edit_the_parcel_list_without_a_reload(hass):
    entry = _tracking_entry(codes=("12345678",))
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "parcels"}
    )
    assert result["step_id"] == "parcels"

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"tracking_codes": [" 1234567890 ", "12345678", "", "1234567890"]},
        )
    reload.assert_not_called()
    assert result["type"] == "create_entry"
    assert result["data"][CONF_PARCELS] == [
        {CONF_TRACKING_CODE: "1234567890"},
        {CONF_TRACKING_CODE: "12345678"},
    ]
    assert result["data"][CONF_POSTAL_CODE] == "1000"


async def test_tracking_options_keep_a_kept_codes_pickup_postal_code(hass):
    entry = _tracking_entry(codes=("12345678", "1234567890"))
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry.data,
        options={
            **entry.options,
            CONF_PARCELS: [
                {CONF_TRACKING_CODE: "12345678", CONF_POSTAL_CODE: "4000"},
                {CONF_TRACKING_CODE: "1234567890", CONF_POSTAL_CODE: "4020"},
            ],
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "parcels"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"tracking_codes": ["12345678", "99999999"]}
    )
    assert result["data"][CONF_PARCELS] == [
        {CONF_TRACKING_CODE: "12345678", CONF_POSTAL_CODE: "4000"},
        {CONF_TRACKING_CODE: "99999999"},
    ]


async def test_tracking_options_refuse_an_invalid_code(hass, monkeypatch):
    monkeypatch.setattr(
        "custom_components.mondial_relay.config_flow.valid_tracking_code",
        lambda code: False,
    )
    entry = _tracking_entry()
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "parcels"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"tracking_codes": ["12345678"]}
    )
    assert result["errors"] == {"base": "invalid_tracking_code"}


async def test_tracking_settings_keep_the_parcels_and_postcode(hass):
    entry = _tracking_entry(codes=("12345678",))
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    assert result["step_id"] == "settings"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 3,
            CONF_INCLUDE_HISTORY: True,
        },
    )
    assert result["type"] == "create_entry"
    assert result["data"] == {
        CONF_POSTAL_CODE: "1000",
        CONF_PARCELS: [{CONF_TRACKING_CODE: "12345678"}],
        CONF_DELIVERED_FILTER_TYPE: "parcels",
        CONF_DELIVERED_FILTER_AMOUNT: 3,
        CONF_INCLUDE_HISTORY: True,
    }
