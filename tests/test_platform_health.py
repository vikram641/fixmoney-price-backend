import pytest
from pydantic import ValidationError
from api.platform_health import HealthConfig

def test_health_defaults():
    config = HealthConfig()
    assert config.failure_limit == 3
    assert config.cooldown_seconds == 900

def test_health_custom():
    assert HealthConfig(failure_limit=5, cooldown_seconds=120).failure_limit == 5

@pytest.mark.parametrize("values", [{"failure_limit": 0}, {"cooldown_seconds": 0}, {"failure_limit": 21}])
def test_health_invalid(values):
    with pytest.raises(ValidationError):
        HealthConfig(**values)
