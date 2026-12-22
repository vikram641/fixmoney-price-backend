import pytest
from scraper.instamart import check_rate_limit, InstamartRateLimited
from api.platform_health import HealthConfig

@pytest.mark.parametrize("status,body", [
    (429, None), (200, {"stack": None, "statusCode": 429}),
    (200, {"statusCode": "429"}),
])
def test_rate_limit(status, body):
    with pytest.raises(InstamartRateLimited):
        check_rate_limit(status, body)

def test_normal_response():
    check_rate_limit(200, {"data": {"cards": []}})

def test_default_cooldown():
    assert HealthConfig().rate_limit_cooldown_seconds == 1800
