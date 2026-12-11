from nbo.utils.masking import mask, preview, register_secret

TOKEN = "123456789:AAH-abcdefghijklmnopqrstuvwxyz012345"


def test_telegram_token_in_url_is_hidden() -> None:
    text = f"400 Client Error for url: https://api.telegram.org/bot{TOKEN}/sendMessage"
    masked = mask(text)
    assert TOKEN not in masked
    assert "<telegram-token>" in masked


def test_known_patterns_are_hidden() -> None:
    masked = mask("sk-ant-api03-abcdefghijkl ntn_abcdefghijklmnopqrstuvwxyz1234 "
                  "Authorization: Bearer abc.def")
    assert "sk-ant-api03" not in masked
    assert "ntn_" not in masked
    assert "abc.def" not in masked


def test_registered_secret_is_hidden_even_without_pattern() -> None:
    register_secret("plain-looking-secret-value")
    assert "plain-looking-secret-value" not in mask("value=plain-looking-secret-value")


def test_short_values_are_not_registered() -> None:
    register_secret("abc")
    assert mask("abc") == "abc"


def test_preview_shows_last_four_only() -> None:
    assert preview("sk-ant-1234567890wxyz") == "••••wxyz"
    assert preview(None) == "not set"
