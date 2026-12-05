import unittest

from app.shared.security.html_sanitizer import sanitize_cms_html


class HtmlSanitizerTests(unittest.TestCase):
    def test_removes_scripts_event_handlers_forms_styles_and_unsafe_urls(self):
        dirty = (
            "<!-- comment --><section><p>Xin chào</p>"
            "<script>alert(1)</script>"
            "<style>body{background:red}</style>"
            "<svg onload='alert(2)'><circle r='10'/></svg>"
            "<img src='/images/logo.png' onerror='alert(3)' alt='Logo' />"
            "<a href='jav&#x61;script:alert(4)' target='_blank'>Bad</a>"
            "<a href='data:text/html,<script>x</script>'>Data</a>"
            "<form action='https://evil.example'><input name='pw' /></form>"
            "<iframe srcdoc='<script>alert(5)</script>'></iframe>"
            "<iframe src='https://evil.example/embed'></iframe>"
            "</section>"
        )
        clean = sanitize_cms_html(dirty)
        self.assertIn("<p>Xin chào</p>", clean)
        self.assertIn('src="/images/logo.png"', clean)
        for forbidden in [
            "<script",
            "<style",
            "<svg",
            "onerror",
            "onload",
            "javascript:",
            "data:text/html",
            "<form",
            "<input",
            "srcdoc",
            "evil.example",
            "comment",
        ]:
            self.assertNotIn(forbidden, clean)

    def test_preserves_wordpress_layout_markup_safe_styles_embeds_and_tokens(self):
        style = (
            "background-color:#860012;color:#fff;padding:16px;"
            "display:flex;gap:12px;position:fixed;"
            "background-image:url(https://evil.example)"
        )
        html = (
            f'<header style="{style}">'
            '<a href="{{home_url}}" style="display:flex;align-items:center">'
            '<img src="{{logo_url}}" alt="CET" width="64" height="64" />'
            "</a>"
            "<nav>{{navigation}}</nav>"
            '<a href="{{facebook_url}}" target="_blank">Facebook</a>'
            '<iframe src="https://www.youtube.com/embed/abc123" title="Video"></iframe>'
            '<iframe src="https://www.google.com/maps/embed?pb=!1m18"></iframe>'
            "</header>"
        )
        clean = sanitize_cms_html(html)
        self.assertIn("<header", clean)
        self.assertIn("display: flex", clean)
        self.assertIn("background-color: #860012", clean)
        self.assertIn('href="{{home_url}}"', clean)
        self.assertIn('src="{{logo_url}}"', clean)
        self.assertIn("{{navigation}}", clean)
        self.assertIn('rel="noopener noreferrer"', clean)
        self.assertIn("https://www.youtube.com/embed/abc123", clean)
        self.assertIn("https://www.google.com/maps/embed", clean)
        self.assertNotIn("position", clean)
        self.assertNotIn("background-image", clean)
        self.assertNotIn("evil.example", clean)

    def test_blocks_unlisted_google_iframe_paths(self):
        clean = sanitize_cms_html(
            '<iframe src="https://www.google.com/search?q=test"></iframe>'
        )
        self.assertNotIn("<iframe", clean)

    def test_preserves_gutenberg_block_markers_and_cite_while_validating_attr(self):
        html = (
            '<blockquote data-block-type="quote">'
            "<p>Trích dẫn mẫu</p><cite>— Khoa CNTT</cite></blockquote>"
            '<div data-block-type="bad;javascript:x()">Nội dung</div>'
        )
        clean = sanitize_cms_html(html)
        self.assertIn('data-block-type="quote"', clean)
        self.assertIn("<cite>— Khoa CNTT</cite>", clean)
        self.assertNotIn("javascript:", clean)
        self.assertIn("<div>Nội dung</div>", clean)
