import logging

DOMAIN = "mistral_vibe_usage"
CONF_ADMIN_API_KEY = "admin_api_key"
DEFAULT_SCAN_INTERVAL = 900  # seconds; options range 300..86400
MIN_SCAN_INTERVAL = 300
MAX_SCAN_INTERVAL = 86400
WHOAMI_URL = "https://console.mistral.ai/api/vibe/whoami"
API_BASE = "https://api.mistral.ai"
SUBSCRIPTION_URL = "https://api.mistral.ai/v1/billing/subscription"
BUDGET_URL = "https://api.mistral.ai/v1/billing/budget"
ADMIN_API_BASE = "https://api.mistral.ai/v1/admin"
LOGGER = logging.getLogger(__package__)
