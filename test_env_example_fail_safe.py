from pathlib import Path

from ggp_runtime_config import resolve_trading_mode


ROOT = Path(__file__).resolve().parent


def _read_simple_env_file(path):
    values = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def test_env_example_defaults_to_paper_even_when_credentials_are_supplied():
    template = _read_simple_env_file(ROOT / ".env.example")
    assert template["PAPER_MODE"].lower() == "true"
    assert template["ENABLE_LIVE_TRADING"].lower() == "false"

    # A user who only supplies credentials must not accidentally enable LIVE.
    template["BINGX_API_KEY"] = "test-key"
    template["BINGX_API_SECRET"] = "test-secret"
    paper_mode, mode_live, reason = resolve_trading_mode(template)

    assert paper_mode is True
    assert mode_live is False
    assert "PAPER_MODE enabled" in reason


def test_live_requires_both_explicit_switches_and_credentials():
    env = {
        "PAPER_MODE": "false",
        "ENABLE_LIVE_TRADING": "true",
        "BINGX_API_KEY": "test-key",
        "BINGX_API_SECRET": "test-secret",
    }
    assert resolve_trading_mode(env) == (
        False, True, "LIVE explicitly acknowledged with credentials"
    )
