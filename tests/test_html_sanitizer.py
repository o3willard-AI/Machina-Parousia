"""MP-50a: the send-side HTML sanitizer (issue #50 prep).

`sanitize_html` is a strip-list sanitizer built on stdlib `html.parser`
(no new dependency, no whitelist parser). It exists so a business agent can
send structured content (tables, headings, links) while a forwarded
prompt-injection payload can never reach the recipient's mail client as
executable markup. The transport wiring (send_email `html_body`) is a
separate slice (wi-mp-50b) — this suite pins the PURE function only.
"""

from parousia.guard.html_sanitizer import sanitize_html


class TestStripListElements:
    # Mutation check: removing "script" from STRIP_ELEMENTS (or deleting the
    # subtree-skip branch) makes this test fail — the script survives.
    def test_gate_script_stripped_h1_survives_exactly(self):
        # The brief's exact gate case: byte-for-byte.
        assert sanitize_html('<script>alert(1)</script><h1>x</h1>') == "<h1>x</h1>"

    # Mutation check: removing "style" from STRIP_ELEMENTS fails this test.
    def test_style_subtree_stripped(self):
        assert (
            sanitize_html("<style>body{}</style><p>t</p>")
            == "<p>t</p>"
        )

    # Mutation check: deleting the skip-stack branch that suppresses the
    # CONTENT of a stripped element fails this — the nested text escapes.
    def test_nested_content_of_stripped_element_is_gone(self):
        out = sanitize_html('<form action="/x"><div>secret form UI</div></form><p>after</p>')
        assert out == "<p>after</p>"

    def test_iframe_object_form_subtrees_removed(self):
        for tag, close in (
            ("iframe", "</iframe>"),
            ("object", "</object>"),
            ("form", "</form>"),
        ):
            html = f'<{tag}><b>inner</b></{tag}><p>survivor</p>'
            assert sanitize_html(html) == "<p>survivor</p>", tag

    # Mutation check: treating embed as a subtree element (instead of the
    # void element it is) swallows the rest of the document — an unclosed
    # <embed> would eat <p>survivor</p> and fail this test.
    def test_embed_is_void_tag_dropped_not_subtree(self):
        assert sanitize_html('<embed src="x.swf"><p>survivor</p>') == "<p>survivor</p>"

    def test_self_closing_stripped_tag_dropped_and_rest_survives(self):
        assert (
            sanitize_html('<iframe src="https://evil.example"/>')
            == ""
        )
        assert (
            sanitize_html('<iframe src="https://evil.example"/><p>x</p>')
            == "<p>x</p>"
        )

    # Mutation check: dropping the "still-inside-a-stripped-subtree at
    # close()" fail-closed behavior lets a deliberately unclosed <script>
    # leak everything after it; this test pins that it does not.
    def test_unclosed_script_fails_closed(self):
        assert sanitize_html("<script>alert(1)<h1>x</h1>") == ""


class TestEventHandlers:
    # Mutation check: deleting the `attr.startswith("on")` strip fails both
    # of these — the handler attribute survives.
    def test_onclick_stripped_from_valid_tag(self):
        out = sanitize_html('<button onclick="alert(1)">Go</button>')
        assert out == "<button>Go</button>"

    def test_onerror_stripped_and_tag_kept(self):
        out = sanitize_html('<img src="https://x.example/i.png" onerror="a()">')
        assert out == '<img src="https://x.example/i.png">'

    def test_bare_on_handler_attribute_stripped(self):
        out = sanitize_html("<button onclick>Go</button>")
        assert out == "<button>Go</button>"


class TestJavascriptUrls:
    # Mutation check: deleting the javascript: scheme check fails this —
    # the dangerous href survives with its URL intact.
    def test_gate_javascript_href_removed_entirely(self):
        out = sanitize_html('<a href="javascript:alert(1)">click</a>')
        assert out == "<a>click</a>"
        assert "javascript" not in out

    def test_javascript_in_src_action_background(self):
        assert sanitize_html('<a action="javascript:x">') == "<a>"
        assert (
            sanitize_html('<table background="javascript:x"><tr><td>y</td></tr></table>')
            == "<table><tr><td>y</td></tr></table>"
        )
        assert (
            sanitize_html('<img src="javascript:alert(1)">') == "<img>"
        )

    def test_mixed_case_and_whitespace_obfuscated_javascript(self):
        # Browsers strip tab/newline/CR anywhere inside a URL before
        # resolving the scheme; the sanitizer must check the same way.
        assert sanitize_html('<a href="jAvAsCrIpT:alert(1)">x</a>') == "<a>x</a>"
        assert sanitize_html('<a href="jav\tascript:alert(1)">x</a>') == "<a>x</a>"
        assert sanitize_html('<a href="java\nscript:alert(1)">x</a>') == "<a>x</a>"

    def test_entity_decoded_javascript(self):
        # html.parser unescapes attribute values, so entity-encoded
        # schemes arrive decoded — the check must see through it.
        assert sanitize_html('<a href="&#106;avascript:alert(1)">x</a>') == "<a>x</a>"


class TestLegitimateMarkupPreserved:
    # The whole point: a business table passes through unchanged.
    def test_gate_table_survives_unchanged(self):
        html = (
            '<table><tr><th>Name</th><th>Qty</th></tr>'
            '<tr><td>Widget</td><td>3</td></tr></table>'
        )
        assert sanitize_html(html) == html

    def test_links_headings_bold_survive_with_attributes(self):
        html = '<h2>Report</h2><p><b>bold</b> and <a href="https://example.com/page?a=1&amp;b=2">a link</a></p>'
        assert sanitize_html(html) == html

    def test_bare_boolean_attributes_preserved(self):
        html = "<input disabled>"
        assert sanitize_html(html) == "<input disabled>"


class TestOtherVectors:
    # Comments can carry IE conditional-execution payloads; they are not
    # legitimate visible markup, so they are dropped.
    def test_comments_dropped(self):
        assert sanitize_html("a<!--[if IE]><script>x</script><![endif]-->b") == "ab"

    # Processing instructions and declarations are dropped too.
    def test_pi_and_decl_dropped(self):
        assert sanitize_html("a<?php evil(); ?>b<!DOCTYPE html>c") == "abc"
