"""Keeps one-time secrets out of the access log. Reset links carry their token in the query string, and uvicorn's
access log writes the full request path, so the token would be stored in plain text. This filter redacts it."""
import logging
import re

_TOKEN = re.compile(r"((?:token|nonce|state)=)[^&\s\"']+")


def redact(text: str) -> str:
    return _TOKEN.sub(r"\1[redacted]", text)


class RedactSecrets(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if record.args:
            record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        return True


def install() -> None:
    logging.getLogger("uvicorn.access").addFilter(RedactSecrets())
