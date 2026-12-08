"""Send-side HTML sanitizer (MP-50a, issue #50 prep).

`sanitize_html` is the single entry point wi-mp-50b wires into
`send_email(..., html_body=...)` before the HTML ever becomes a MIME part.

WHY A STRIP LIST, AND WHY STDLIB
--------------------------------
The HTML is agent-generated: semi-trusted input a business agent assembled,
possibly by pasting fragments it was handed — including fragments from
emails it read. A forwarded prompt-injection payload must not reach the
recipient's mail client as executable markup, so script/style/iframe/...
subtrees, `on*` event handlers, and `javascript:` URLs are removed BEFORE
transport. The brief's design is a strip list built on stdlib
``html.parser`` — deliberately NOT a full whitelist parser and NOT a new
dependency (issue #50: "use the stdlib (html.parser) only").

WHAT IS REMOVED
---------------
- element subtrees: <script>, <style>, <iframe>, <object>, <embed>, <form>
  (<embed> is a void tag: the tag itself is dropped, no subtree). While
  inside a stripped subtree EVERYTHING is suppressed (text, tags,
  attributes) until the subtree's close tag. An unclosed stripped element
  suppresses to end-of-input — fail closed, never leak.
- attributes: every ``on*`` event handler (onclick, onerror, ...), bare or
  valued.
- attributes: ``href``/``src``/``action``/``background`` whose URL resolves
  to the ``javascript:`` scheme. The WHOLE attribute is dropped (the URL
  is gone, not neutralised in place). The scheme check mirrors how a
  browser resolves URLs: the value is entity-decoded (html.parser already
  decodes attribute values), stripped of embedded tab/newline/CR and
  leading whitespace, then lower-cased — so ``jAvAsCrIpT:``,
  ``jav\\tascript:`` and ``&#106;avascript:`` are all caught.
- comments (IE conditional-execution payloads), processing instructions,
  and declarations.

Everything else — headings, tables, links, bold, boolean attributes —
passes through with tags, attributes, and text intact.
"""

from html import escape, unescape
from html.parser import HTMLParser

__all__ = ["sanitize_html"]

# Elements whose ENTIRE subtree is removed. <embed> is deliberately absent:
# it is a void element (no closing tag), so it is dropped as a bare tag
# instead of opening a subtree that an unclosed occurrence would never end.
_STRIP_SUBTREE_ELEMENTS = frozenset({"script", "style", "iframe", "object", "form"})
_STRIP_VOID_ELEMENTS = frozenset({"embed"})

# Attributes carrying a URL whose scheme must never be `javascript:`.
_URL_ATTRIBUTES = frozenset({"href", "src", "action", "background"})

# The forbidden URL scheme. The check runs on a normalised copy of the
# attribute value (see _is_javascript_url).
_JAVASCRIPT_SCHEME = "javascript:"


def _is_javascript_url(value: str) -> bool:
    """Reports whether an attribute value resolves to the javascript: scheme.

    Browsers strip TAB, LF, and CR anywhere inside a URL and ignore leading
    whitespace/control characters before resolving the scheme, so the check
    must normalise the same way or it can be bypassed with
    ``jav\\tascript:``. The value arrives entity-DECODED from html.parser,
    so entity-encoded schemes (``&#106;avascript:``) are already plain text
    by the time they get here.
    """
    stripped = value.replace("\t", "").replace("\n", "").replace("\r", "")
    # Drop leading whitespace/control bytes the same way a URL parser does.
    stripped = stripped.lstrip(" \x00\x01\x02\x03\x04\x05\x06\x07\x08\x0b\x0c\x0e\x0f\x10\x11\x12\x13\x14\x15\x16\x17\x18\x19\x1a\x1b\x1c\x1d\x1e\x1f")
    return stripped.lower().startswith(_JAVASCRIPT_SCHEME)


def _safe_attrs(attrs) -> list:
    """Filters a parsed attribute list down to the keepable pairs.

    Drops (a) every `on*` event handler, bare or valued, and (b) the four
    URL attributes when their value resolves to javascript: — the whole
    attribute goes, so the dangerous URL never reaches the wire.
    """
    kept = []
    for name, value in attrs:
        if name.startswith("on"):
            continue
        if name in _URL_ATTRIBUTES and value is not None and _is_javascript_url(value):
            continue
        kept.append((name, value))
    return kept


def _render_attrs(attrs: list) -> str:
    """Re-renders a filtered attribute list for tag reconstruction."""
    parts = []
    for name, value in attrs:
        if value is None:
            parts.append(f" {name}")
        else:
            parts.append(f' {name}="{escape(value, quote=True)}"')
    return "".join(parts)


class _SanitizingParser(HTMLParser):
    """Streams events into a sanitised copy of the input.

    Output is a list of fragments; `_skip_stack` holds the stripped
    elements currently open. While it is non-empty every event is
    suppressed, and an end tag pops entries so the subtree ends where the
    document says it does.
    """

    def __init__(self):
        # convert_charrefs=True (the default) merges character references
        # into handle_data as decoded text, which is what lets the output
        # re-escape text exactly once.
        super().__init__(convert_charrefs=True)
        self._out = []
        self._skip_stack = []

    # -- suppressed-subtree bookkeeping --------------------------------

    @property
    def _suppressed(self) -> bool:
        return bool(self._skip_stack)

    def _pop_through(self, tag: str):
        """Ends the innermost stripped subtree the close tag matches.

        Pops through any un-closed nested stripped elements so
        ``<iframe><object></iframe>`` ends at ``</iframe>`` the way a
        browser's implied-end-tag handling would.
        """
        if tag in self._skip_stack:
            while self._skip_stack:
                if self._skip_stack.pop() == tag:
                    break

    # -- tag events -----------------------------------------------------

    def handle_starttag(self, tag, attrs):
        if tag in _STRIP_VOID_ELEMENTS:
            return  # dropped tag; embed has no subtree
        if self._suppressed:
            if tag in _STRIP_SUBTREE_ELEMENTS:
                self._skip_stack.append(tag)
            return
        if tag in _STRIP_SUBTREE_ELEMENTS:
            self._skip_stack.append(tag)
            return
        self._out.append(f"<{tag}{_render_attrs(_safe_attrs(attrs))}>")

    def handle_startendtag(self, tag, attrs):
        # Self-closing form: never opens a subtree, whatever the element.
        if self._suppressed:
            return
        if tag in _STRIP_SUBTREE_ELEMENTS or tag in _STRIP_VOID_ELEMENTS:
            return
        self._out.append(f"<{tag}{_render_attrs(_safe_attrs(attrs))}/>")

    def handle_endtag(self, tag):
        if self._suppressed:
            self._pop_through(tag)
            return
        if tag in _STRIP_SUBTREE_ELEMENTS or tag in _STRIP_VOID_ELEMENTS:
            return  # a stray close tag for a stripped element
        self._out.append(f"</{tag}>")

    def handle_data(self, data):
        if self._suppressed:
            return
        # The data is already entity-DECODED; re-escape once so bare `&`,
        # `<`, and `>` in text cannot take on tag/attribute meaning. This
        # is idempotent for already-clean input: "x" stays "x".
        self._out.append(escape(data, quote=False))

    # -- noise dropped outright ------------------------------------------

    def handle_comment(self, data):
        # Comments can carry IE conditional-execution payloads
        # (<!--[if IE]><script>...) and are not visible markup.
        pass

    def handle_decl(self, decl):
        pass

    def handle_pi(self, data):
        pass

    def unknown_decl(self, data):
        pass

    # -- entity refs only fire when convert_charrefs leaves them (inside
    # script/style CDATA) — both are suppressed subtrees, so dropping them
    # is right and re-escaping them would be a bug.

    def handle_entityref(self, name):
        if not self._suppressed:
            self._out.append(escape(unescape(f"&{name};"), quote=False))

    def handle_charref(self, name):
        if not self._suppressed:
            self._out.append(escape(unescape(f"&#{name};"), quote=False))

    # -- result ------------------------------------------------------------

    def result(self) -> str:
        return "".join(self._out)


def sanitize_html(html: str) -> str:
    """Returns a sanitised copy of ``html`` (strip-list, stdlib-only).

    Removes script/style/iframe/object/embed/form subtrees, every ``on*``
    event-handler attribute, and ``javascript:`` URLs in
    href/src/action/background. Everything else — headings, tables, links,
    bold, boolean attributes, ordinary text — survives intact. Comments,
    processing instructions, and declarations are dropped.
    """
    parser = _SanitizingParser()
    parser.feed(html)
    parser.close()
    return parser.result()
