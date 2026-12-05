import unittest

from app.modules.article.schemas.admin import ArticleCreateRequest, ArticleUpdateRequest


class ArticleSchemaRefactorTests(unittest.TestCase):
    def test_article_create_and_update_sanitize_html_and_clean_empty_strings(self):
        req = ArticleCreateRequest(
            category_id="",
            translations={
                "vi": {
                    "title": "Bài viết HTML",
                    "slug": "bai-viet-html",
                    "content": (
                        '<section style="padding:12px">'
                        "<h2>Mục 1</h2><script>bad()</script></section>"
                    ),
                }
            },
        )
        self.assertIsNone(req.category_id)
        self.assertIn("<h2>Mục 1</h2>", req.translations["vi"].content)
        self.assertNotIn("<script", req.translations["vi"].content)

        upd = ArticleUpdateRequest(
            thumbnail_object_key="",
            translations={
                "vi": {
                    "title": "Cập nhật",
                    "slug": "cap-nhat",
                    "content": '<p>OK</p><img src="/a.png" onerror="x()">',
                }
            },
        )
        self.assertIsNone(upd.thumbnail_object_key)
        self.assertNotIn("onerror", upd.translations["vi"].content)


if __name__ == "__main__":
    unittest.main()
