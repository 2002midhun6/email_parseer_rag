import logging

logger = logging.getLogger(__name__)
try:
    import nh3
except ImportError:          # fail closed: no sanitizer means no HTML is shown
    nh3 = None

ALLOWED_TAGS = {
    "p", "br", "b", "i", "u", "strong", "em", "ul", "ol", "li", "blockquote", "pre", "code",
    "table", "thead", "tbody", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
    "span", "div", "hr", "a",
}


def sanitize_html(html):
    if not html or nh3 is None:
        return ""
    return nh3.clean(
        html, tags=ALLOWED_TAGS, attributes={"a": {"href"}},
        url_schemes={"http", "https", "mailto"}, link_rel="noopener noreferrer nofollow",
    )


def build_srcdoc(html):
    """Sanitized HTML wrapped with a no-network CSP, for a sandboxed iframe."""
    clean = sanitize_html(html)
    if not clean:
        return ""
    return ("<!doctype html><meta charset='utf-8'>"
            "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            "<style>body{font-family:sans-serif;font-size:14px;margin:12px}</style>" + clean)
