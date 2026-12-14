import pytest

from backend.access import is_results_denied
from recon_engine import governance as gov


def test_results_statements():
    stmts = gov.results_statements("sandbox", "recon_results", "recon-studio-users", "inv team")
    joined = "\n".join(stmts)
    assert "GRANT USE CATALOG ON CATALOG `sandbox` TO `recon-studio-users`" in joined
    assert "GRANT USE SCHEMA, SELECT, EXECUTE ON SCHEMA `sandbox`.`recon_results`" in joined
    assert "is_account_group_member('inv team')" in joined
    assert "WHEN v IS NULL THEN NULL" in joined  # missing-side NULLs stay visible
    assert f"ELSE '{gov.HIDDEN}'" in joined
    for c in ("source_value", "target_value"):
        assert (
            f"ALTER TABLE `sandbox`.`recon_results`.`recon_mismatch` ALTER COLUMN {c}"
            " SET MASK `sandbox`.`recon_results`.`mismatch_value_mask`"
        ) in joined


def test_group_names_are_checked():
    with pytest.raises(ValueError):
        gov.results_statements("c", "s", "x`; DROP TABLE t; --", "inv")
    with pytest.raises(ValueError):
        gov.results_statements("c", "s", "users", "inv'); --")
    assert gov.q("a`b") == "`a``b`"


def test_revokes_keep_owner_and_inherited():
    grants = [
        {"principal": "runner@x.com", "action_type": "ALL_PRIVILEGES", "object_type": "SCHEMA"},
        {"principal": "analysts", "action_type": "SELECT", "object_type": "SCHEMA"},
        {"principal": "analysts", "action_type": "USE_SCHEMA", "object_type": "SCHEMA"},
        {"principal": "everyone", "action_type": "USE_CATALOG", "object_type": "CATALOG"},
        {"principal": "someone", "action_type": "OWN", "object_type": "SCHEMA"},
    ]
    out = gov.revokes("SCHEMA", "`c`.`lb`", grants, owner="runner@x.com")
    assert out == [
        "REVOKE SELECT ON SCHEMA `c`.`lb` FROM `analysts`",
        "REVOKE USE SCHEMA ON SCHEMA `c`.`lb` FROM `analysts`",
    ]


def test_catalog_exposure():
    grants = [
        {"principal": "users", "action_type": "USE_CATALOG", "object_type": "CATALOG"},
        {"principal": "analysts", "action_type": "SELECT", "object_type": "CATALOG"},
        {"principal": "admins", "action_type": "ALL_PRIVILEGES", "object_type": "CATALOG"},
        {"principal": "runner", "action_type": "SELECT", "object_type": "CATALOG"},
    ]
    assert gov.catalog_exposure(grants, {"runner"}) == [
        "admins: ALL_PRIVILEGES",
        "analysts: SELECT",
    ]


def test_results_denied_detection():
    msg = (
        "[INSUFFICIENT_PERMISSIONS] Insufficient privileges: User does not have USE SCHEMA"
        " on Schema 'sandbox.recon_results'. SQLSTATE: 42501"
    )
    assert is_results_denied(msg, "sandbox", "recon_results")
    msg2 = "[INSUFFICIENT_PERMISSIONS] ... on Table `sandbox`.`recon_results`.`recon_mismatch`"
    assert is_results_denied(msg2, "sandbox", "recon_results")
    # A compared table, not the results schema: handled by the per-table rule instead.
    assert not is_results_denied(
        "[INSUFFICIENT_PERMISSIONS] ... on Table 'sandbox.recon_test.orders_source'",
        "sandbox",
        "recon_results",
    )
    assert not is_results_denied("[PARSE_SYNTAX_ERROR] near recon_results", "sandbox", "x")
