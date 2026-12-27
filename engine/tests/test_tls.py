"""Upstream TLS profiles."""

from __future__ import annotations


from app.tls import (
    DEFAULT_PROFILE,
    PROFILES,
    options_for,
    patch_version_probe,
    resolve_ciphers,
    supported_ciphers,
    validate_ciphers,
)


def test_every_profile_is_accepted_by_openssl() -> None:
    """A profile OpenSSL rejects would turn every upstream request into a
    502, so they are checked here rather than discovered in the field."""
    for name, profile in PROFILES.items():
        if profile["ciphers"]:
            validate_ciphers(profile["ciphers"])
        assert profile["label"], f"{name} needs a label"


def test_options_for_maps_a_profile_to_mitmproxy_options() -> None:
    opts = options_for("chrome")
    assert set(opts) == {
        "ciphers_server",
        "tls_ecdh_curve_server",
        "tls_version_server_min",
        "tls_version_server_max",
    }
    assert opts["ciphers_server"] == PROFILES["chrome"]["ciphers"]


def test_an_unknown_profile_falls_back_to_the_default() -> None:
    """Reading a stale setting must not take the engine down."""
    assert options_for("nonsense") == options_for(DEFAULT_PROFILE)


def test_cipher_catalogue_contains_only_configurable_unique_suites() -> None:
    catalogue = supported_ciphers()
    names = [cipher["name"] for cipher in catalogue]
    assert names
    assert len(names) == len(set(names))
    assert all(cipher["protocol"] != "TLSv1.3" for cipher in catalogue)
    assert all(cipher["strength_bits"] > 0 for cipher in catalogue)
    assert any(cipher["recommended"] for cipher in catalogue)


def test_cipher_expression_is_resolved_in_offer_order() -> None:
    assert resolve_ciphers(
        "ECDHE-RSA-AES128-GCM-SHA256:ECDHE-RSA-AES256-GCM-SHA384"
    ) == (
        "ECDHE-RSA-AES128-GCM-SHA256",
        "ECDHE-RSA-AES256-GCM-SHA384",
    )


def test_default_resolution_matches_mitmproxy_not_openssl_alias() -> None:
    resolved = resolve_ciphers(None)
    assert resolved[0] == "ECDHE-ECDSA-AES128-GCM-SHA256"
    assert "RSA-PSK-AES256-GCM-SHA384" not in resolved


def test_version_probe_patch_survives_an_openssl_that_raises() -> None:
    """mitmproxy builds a warning by asking OpenSSL about every TLS
    version, and OpenSSL 3.5 raises when asked about SSL3 instead of
    answering False. That crash would surface as a 500 from our API."""
    from mitmproxy.net import tls as net_tls

    patch_version_probe()
    # Must answer rather than raise, whatever this build supports.
    assert net_tls.is_supported_version(net_tls.Version.SSL3) in (True, False)
    assert net_tls.is_supported_version(net_tls.Version.TLS1_2) is True


def test_patching_twice_is_harmless() -> None:
    patch_version_probe()
    assert patch_version_probe() is False, "already patched"
