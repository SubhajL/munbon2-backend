from src.config.settings import Settings


def _base_settings_payload() -> dict[str, str]:
    return {
        "timescale_url": "postgresql://example",
        "postgres_url": "postgresql://example",
        "redis_url": "redis://localhost:6379/3",
        "cors_origins": "http://a.example,http://b.example",
    }


def test_settings_parses_comma_separated_cors_origins():
    payload = _base_settings_payload()
    settings = Settings.model_validate(payload)

    assert settings.cors_origins_list == [
        "http://a.example",
        "http://b.example",
    ]


def test_settings_ignores_unknown_environment_keys():
    payload = _base_settings_payload()
    payload["unused_key"] = "value"

    settings = Settings.model_validate(payload)

    assert not hasattr(settings, "unused_key")


def test_hydraulic_model_release_path_is_optional_and_exact():
    payload = _base_settings_payload()
    assert Settings.model_validate(payload).hydraulic_model_release_path is None

    payload["hydraulic_model_release_path"] = "/models/engineering-prior-v1.json"
    assert (
        Settings.model_validate(payload).hydraulic_model_release_path
        == "/models/engineering-prior-v1.json"
    )


def test_commandability_approval_path_is_optional_and_exact():
    payload = _base_settings_payload()
    assert Settings.model_validate(payload).commandability_approval_path is None

    payload["commandability_approval_path"] = "/approvals/commandability-v1.json"
    assert (
        Settings.model_validate(payload).commandability_approval_path
        == "/approvals/commandability-v1.json"
    )
