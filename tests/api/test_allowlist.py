import pytest
from pydantic import ValidationError

from api.core.allowlist import is_allowed
from api.core.settings import Settings

LISTED_WA_ID = "573001234567"
STRANGER_WA_ID = "573009999999"


# A listed number passes and an unlisted one does not, like before the wildcard existed.
def test_listed_number_only_is_allowed():
    allowed = {LISTED_WA_ID}

    assert is_allowed([LISTED_WA_ID], allowed)
    assert not is_allowed([STRANGER_WA_ID], allowed)


# An empty list still means nobody, so the safe default does not change.
def test_empty_allowlist_allows_nobody():
    assert not is_allowed([STRANGER_WA_ID], set())


# The wildcard lets anyone in, including callers that only have a bsuid.
def test_wildcard_allows_everybody():
    assert is_allowed([STRANGER_WA_ID], {"*"})
    assert is_allowed([None, "bsuid-xyz"], {"*"})


# Any one matching identifier is enough, and missing ones (None) are ignored.
def test_any_listed_identifier_is_enough():
    assert is_allowed([None, LISTED_WA_ID], {LISTED_WA_ID})


# The env value "*" parses into the wildcard entry.
def test_wildcard_is_read_from_env(monkeypatch):
    monkeypatch.setenv("ALLOWED_WA_IDS", "*")

    assert Settings(_env_file=None).ALLOWED_WA_IDS == {"*"}


# Open bot plus simulated orders is the supported demo setup.
@pytest.mark.parametrize("order_mode", ["dry_run", "handoff"])
def test_wildcard_boots_without_real_charges(monkeypatch, order_mode):
    monkeypatch.setenv("ALLOWED_WA_IDS", "*")
    monkeypatch.setenv("ORDER_MODE", order_mode)

    assert Settings(_env_file=None).ORDER_MODE == order_mode


# Open bot plus live orders must refuse to boot, so strangers can never trigger charges.
def test_wildcard_with_live_orders_refuses_to_boot(monkeypatch):
    monkeypatch.setenv("ALLOWED_WA_IDS", "*")
    monkeypatch.setenv("ORDER_MODE", "live")

    with pytest.raises(ValidationError) as raised:
        Settings(_env_file=None)

    assert "live" in str(raised.value)
