"""Independent literal contract tests for public integration constants."""

from custom_components.mistral_vibe_usage import const


def test_constant_literals_match_the_public_contract() -> None:
    """Pin literal values so a constant edit cannot update its own expectation."""
    assert const.WHOAMI_URL == "https://console.mistral.ai/api/vibe/whoami"
    assert const.API_BASE == "https://api.mistral.ai"
    assert const.SUBSCRIPTION_URL == "https://api.mistral.ai/v1/billing/subscription"
    assert const.BUDGET_URL == "https://api.mistral.ai/v1/billing/budget"
    assert const.ADMIN_API_BASE == "https://api.mistral.ai/v1/admin"
    assert const.DOMAIN == "mistral_vibe_usage"
    assert const.CONF_ADMIN_API_KEY == "admin_api_key"
    assert const.DEFAULT_SCAN_INTERVAL == 900
    assert const.MIN_SCAN_INTERVAL == 300
    assert const.MAX_SCAN_INTERVAL == 86400
