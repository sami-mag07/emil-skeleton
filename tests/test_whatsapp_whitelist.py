from bot.whatsapp_openwa import _verify_signature, is_allowed


def test_allowed_number_with_wa_suffix():
    assert is_allowed("4917112345678@c.us", "4917112345678")


def test_allowed_number_with_plus_and_spaces():
    assert is_allowed("4917112345678@c.us", "+49 171 12345678")


def test_wrong_number_rejected():
    assert not is_allowed("4915100000000@c.us", "4917112345678")


def test_missing_sender_rejected():
    assert not is_allowed(None, "4917112345678")
    assert not is_allowed("", "4917112345678")


def test_empty_whitelist_rejects_everything():
    assert not is_allowed("4917112345678@c.us", "")


def test_non_numeric_sender_rejected():
    assert not is_allowed("status@broadcast", "4917112345678")


def test_signature_roundtrip():
    import hashlib
    import hmac

    raw = b'{"event":"message.received"}'
    good = "sha256=" + hmac.new(b"geheim", raw, hashlib.sha256).hexdigest()
    assert _verify_signature("geheim", raw, good)
    assert not _verify_signature("geheim", raw, "sha256=deadbeef")
    assert not _verify_signature("geheim", raw, "")
