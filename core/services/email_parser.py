import logging
import re
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime

logger = logging.getLogger(__name__)
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


class EmailParseError(Exception):
    pass


def load_message(path):
    try:
        with open(path, "rb") as fh:
            return BytesParser(policy=policy.default).parse(fh)
    except Exception as exc:
        logger.exception("EML parse failed")
        raise EmailParseError(f"Could not parse EML: {exc}") from exc


def _header(msg, name):
    try:
        value = msg.get(name)
        return _CTRL.sub(" ", str(value)).strip() if value is not None else ""
    except Exception:
        return ""


def _addresses(msg, name):
    try:
        values = [str(v) for v in msg.get_all(name, [])]
        return [f"{n} <{a}>" if n else a for n, a in getaddresses(values) if a]
    except Exception:
        return []


def _body(msg, subtype):
    try:
        part = msg.get_body(preferencelist=(subtype,))
        if part is None or part.get_content_disposition() == "attachment":
            return ""
        return part.get_content()
    except Exception:
        logger.warning("Could not decode %s body", subtype)
        return ""


def extract_metadata(msg):
    try:
        sent = parsedate_to_datetime(_header(msg, "date")) if _header(msg, "date") else None
    except Exception:
        sent = None
    return {
        "message_id": _header(msg, "message-id"),
        "subject": _header(msg, "subject"),
        "sender": _header(msg, "from"),
        "recipients": _addresses(msg, "to"),
        "cc": _addresses(msg, "cc"),
        "sent_date": sent,
        "date_raw": _header(msg, "date"),
        "text_body": _body(msg, "plain"),
        "html_body": _body(msg, "html"),
        "is_malformed": bool(msg.defects),
        "defects": [type(d).__name__ for d in msg.defects][:20],
    }