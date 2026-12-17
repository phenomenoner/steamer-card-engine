import pytest

from steamer_card_engine.workshop_v3_auth import (
    MAX_BODY_BYTES, LocalAuthority, valid_identifier,
)


@pytest.fixture
def policy():
    return LocalAuthority.issue(frozenset({"127.0.0.1:8000", "localhost:8000"}),
                                frozenset({"http://localhost:5173"}))


def admit(policy, **changes):
    args = dict(peer="127.0.0.1", host="127.0.0.1:8000", origin=None,
                authorization=f"Bearer {policy.operator_token}", capability="start",
                body_size=0)
    args.update(changes)
    return policy.authorize(**args)


def test_distinct_session_credentials_and_capability_matrix(policy):
    assert policy.operator_token != policy.author_token
    assert policy.operator_token not in repr(policy)
    for capability in ("read", "settings", "preflight", "start", "control", "paper", "diagnostics"):
        assert admit(policy, capability=capability).allowed
        assert not admit(policy, capability=capability,
                         authorization=f"Bearer {policy.author_token}").allowed
    for capability in ("catalog", "compile", "dry_run", "propose"):
        assert admit(policy, capability=capability,
                     authorization=f"Bearer {policy.author_token}").allowed
        assert not admit(policy, capability=capability).allowed
    assert not admit(policy, capability="live").allowed


@pytest.mark.parametrize("changes,reason", [
    ({"peer": "192.0.2.1"}, "peer_denied"),
    ({"peer": "localhost"}, "peer_denied"),
    ({"host": "attacker.invalid"}, "host_denied"),
    ({"host": "localhost:8000@attacker.invalid"}, "host_denied"),
    ({"origin": "null"}, "origin_denied"),
    ({"origin": "https://localhost:5173"}, "origin_denied"),
    ({"origin": "http://localhost:5173/"}, "origin_denied"),
    ({"authorization": None}, "credential_denied"),
    ({"authorization": "Bearer invalid"}, "credential_denied"),
    ({"authorization": "Bearer 非ascii"}, "credential_denied"),
    ({"body_size": MAX_BODY_BYTES + 1}, "body_denied"),
    ({"body_size": True}, "body_denied"),
    ({"identifier": "../path"}, "identifier_denied"),
])
def test_denials_are_fixed_and_never_echo_request(policy, changes, reason):
    decision = admit(policy, **changes)
    assert not decision.allowed and decision.reason == reason
    assert policy.operator_token not in repr(decision)
    assert policy.author_token not in repr(decision)


def test_allowed_origin_and_loopback_ipv6(policy):
    assert admit(policy, peer="::1", origin="http://localhost:5173",
                 body_size=MAX_BODY_BYTES, identifier="demo-1.v2").allowed


@pytest.mark.parametrize("value", ["", ".hidden", "../x", "a/b", "a\\b", "a" * 129, "台股", None])
def test_identifier_rejections(value):
    assert not valid_identifier(value)


def test_policy_rejects_unsafe_configuration(policy):
    with pytest.raises(ValueError):
        LocalAuthority.issue(frozenset({"127.0.0.1:8000"}), frozenset({"*"}))
    with pytest.raises(ValueError):
        LocalAuthority.issue(frozenset({"evil/x"}), frozenset())
    with pytest.raises(ValueError):
        LocalAuthority(policy.allowed_hosts, policy.allowed_origins,
                       policy.operator_token, policy.operator_token)
