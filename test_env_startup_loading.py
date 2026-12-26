from pathlib import Path
ROOT = Path(__file__).resolve().parent
BOT = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
TEMPLATE = (ROOT / ".env.example").read_text(encoding="utf-8")
def test_env_template_is_startup_fallback_only():
    assert 'ENV_TEMPLATE_PATH = os.path.join(ENV_DIR, ".env.example")' in BOT
    assert 'elif os.path.isfile(ENV_TEMPLATE_PATH):' in BOT
    assert 'load_dotenv(dotenv_path=ENV_TEMPLATE_PATH, override=False)' in BOT
def test_real_env_precedes_template():
    assert 'if os.path.isfile(ENV_FILE_PATH):' in BOT
    assert 'load_dotenv(dotenv_path=ENV_FILE_PATH, override=_dotenv_override)' in BOT
def test_template_uses_single_sizing_balance_risk_budget():
    assert "PAPER_MODE=true" in TEMPLATE
    assert "ENABLE_LIVE_TRADING=false" in TEMPLATE
    assert "40% maximum margin allocation" in TEMPLATE
    assert "5/6/7%" in TEMPLATE
    assert "Missing or incomplete evidence defaults to 5%" in TEMPLATE
    assert "7% requires exceptional" in TEMPLATE
    assert "Do not override tiers from .env" in TEMPLATE
