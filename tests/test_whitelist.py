from bot.telegram_bot import is_allowed


def test_allowed_user():
    assert is_allowed(123, 123)


def test_wrong_user_rejected():
    assert not is_allowed(999, 123)


def test_missing_user_rejected():
    assert not is_allowed(None, 123)
