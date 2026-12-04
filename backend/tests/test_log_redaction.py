from app.core.log_redaction import redact


def test_reset_tokens_are_redacted_from_access_log_paths():
    line = 'GET /api/auth/password/token-status?token=Abc123SecretTokenValue456 HTTP/1.1'
    assert "Abc123SecretTokenValue456" not in redact(line)
    assert "token=[redacted]" in redact(line)


def test_other_query_values_are_kept():
    assert redact("GET /api/x?page=2&token=zzzzzzzzzzzzzzzzzzzz&q=y") == "GET /api/x?page=2&token=[redacted]&q=y"
