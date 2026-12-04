from __future__ import annotations

import pytest

from obsidian_mcp import library, server


class FakeResp:
    def __init__(self, status: int = 200, payload=None, body: bytes = b"") -> None:
        self.status_code = status
        self._payload = payload
        self._body = body
        self.headers = {}

    def json(self):
        if self._payload is None:
            raise ValueError
        return self._payload

    def iter_content(self, size):
        yield self._body


@pytest.fixture(autouse=True)
def no_cache_no_wait(monkeypatch: pytest.MonkeyPatch):
    library._cache.clear()
    monkeypatch.setattr(library._arxiv_throttle, "wait", lambda: None)


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch):
    def install(route):
        calls: list[str] = []

        def fake_get(url, params=None, headers=None, timeout=None, stream=None):
            calls.append(url)
            return route(url, params or {})
        monkeypatch.setattr(library.requests, "get", fake_get)
        return calls
    return install


OPDS = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><id>https://www.gutenberg.org/ebooks/authors/search.opds/?query=x</id><title>Authors</title></entry>
<entry><id>https://www.gutenberg.org/ebooks/5258.opds</id>
<title>Ainsi Parlait Zarathoustra (French)</title><content>Friedrich Wilhelm Nietzsche</content></entry>
</feed>"""

BOOK = (
    "Title: Ainsi Parlait Zarathoustra\r\nAuthor: Friedrich Nietzsche\r\n"
    "*** START OF THE PROJECT GUTENBERG EBOOK AINSI ***\r\n"
    "Lorsque Zarathoustra eut atteint sa trentieme annee... le Surhumain est le sens de la terre."
    "\r\n*** END OF THE PROJECT GUTENBERG EBOOK AINSI ***\r\nlicence text"
).encode()


def test_gutenberg_search_skips_sections(web) -> None:
    web(lambda url, p: FakeResp(body=OPDS))
    out = server.search_books("nietzsche", sources=["gutenberg"], language="fr")
    books = out["results"]["gutenberg"]
    assert out["ok"] and len(books) == 1
    assert books[0]["id"] == "5258" and books[0]["readable_here"]


def test_read_gutenberg_strips_licence_and_pages(web) -> None:
    calls = web(lambda url, p: FakeResp(body=BOOK))
    out = server.read_book("gutenberg", "https://www.gutenberg.org/ebooks/5258", max_chars=500)
    assert out["ok"] and out["title"] == "Ainsi Parlait Zarathoustra"
    assert out["text"].startswith("Lorsque") and "licence text" not in out["text"]
    assert out["next_offset"] is None
    found = server.read_book("gutenberg", "5258", find="surhumain")
    assert found["found_at"] > 0
    assert len(calls) == 1  # second read served from cache


def test_archive_refuses_lending_only(web) -> None:
    meta = {"metadata": {"mediatype": "texts", "access-restricted-item": "true"}, "files": []}
    web(lambda url, p: FakeResp(payload=meta))
    out = server.read_book("archive", "somebook0000auth")
    assert not out["ok"] and "Borrow it yourself" in out["error"]


@pytest.mark.parametrize("md", [
    {"mediatype": "texts", "year": "1990", "scanningcenter": "x"},  # too recent
    {"mediatype": "texts", "year": "1900"},  # user upload, not a library scan
    {"mediatype": "texts", "year": "1900", "scanningcenter": "x",
     "collection": ["digitallibraryindia"]},
])
def test_archive_refuses_non_public_domain(web, md) -> None:
    web(lambda url, p: FakeResp(payload={"metadata": md, "files": [{"name": "a_djvu.txt"}]}))
    out = server.read_book("archive", "someitem")
    assert not out["ok"]


def test_archive_reads_old_library_scan(web) -> None:
    md = {"mediatype": "texts", "year": "1887", "scanningcenter": "toronto", "title": "Genealogy"}

    def route(url, p):
        if "/metadata/" in url:
            return FakeResp(payload={"metadata": md, "files": [{"name": "g_djvu.txt"}]})
        assert url.endswith("/download/genealogy00niet/g_djvu.txt")
        return FakeResp(body=b"THE GENEALOGY OF MORALS")
    web(route)
    out = server.read_book("archive", "genealogy00niet")
    assert out["ok"] and out["text"] == "THE GENEALOGY OF MORALS"


def test_openlibrary_borrowable_gives_link(web) -> None:
    doc = {"docs": [{"key": "/works/OL1W", "title": "L'etranger", "ebook_access": "borrowable",
                     "lending_identifier_s": "letranger0000camu"}]}
    web(lambda url, p: FakeResp(payload=doc))
    found = server.search_books("camus", sources=["openlibrary"])
    item = found["results"]["openlibrary"][0]
    assert not item["readable_here"] and item["borrow_url"].endswith("letranger0000camu")
    out = server.read_book("openlibrary", "OL1W")
    assert not out["ok"] and "borrow" in out["error"].lower()


def test_unknown_source_rejected() -> None:
    assert not server.search_books("x", sources=["zlibrary"])["ok"]
    assert not server.read_book("libgen", "1")["ok"]
    assert not server.search_papers("x", sources=["scihub"])["ok"]


def test_arxiv_query_builder() -> None:
    assert library._arxiv_query("attention is all you need") == "all:attention AND all:need"
    assert library._arxiv_query('ti:"surveillance capitalism"') == 'ti:"surveillance capitalism"'


@pytest.mark.parametrize("value,expected", [
    ("1706.03762", "1706.03762"),
    ("https://arxiv.org/abs/1706.03762v7", "1706.03762"),
    ("https://arxiv.org/pdf/2401.01234v2.pdf", "2401.01234"),
    ("arXiv:hep-th/9901001", "hep-th/9901001"),
])
def test_arxiv_ids(value, expected) -> None:
    assert library.arxiv_id(value) == expected


ARXIV_FEED = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
<entry><id>http://arxiv.org/abs/1706.03762v7</id><title>Attention Is
 All You Need</title><summary>The dominant models...</summary>
<published>2017-06-12T17:57:34Z</published><updated>2023-08-02T00:41:18Z</updated>
<author><name>Ashish Vaswani</name></author><arxiv:primary_category term="cs.CL"/></entry>
</feed>"""


def test_search_papers_merges_sources_and_keeps_partial_errors(web) -> None:
    def route(url, p):
        if "arxiv" in url:
            return FakeResp(body=ARXIV_FEED)
        return FakeResp(status=500)
    web(route)
    out = server.search_papers("attention")
    paper = out["results"]["arxiv"][0]
    assert out["ok"] and paper["id"] == "1706.03762" and paper["title"] == "Attention Is All You Need"
    assert paper["category"] == "cs.CL"
    assert "semantic_scholar" in out["errors"]


def test_semantic_scholar_fields(web) -> None:
    data = {"data": [{"paperId": "abc", "title": "T", "year": 2020, "authors": [{"name": "A"}],
                      "externalIds": {"ArXiv": "2001.00001", "DOI": "10.1/x"},
                      "openAccessPdf": {"url": "https://example.org/t.pdf"},
                      "tldr": {"text": "short"}}]}
    web(lambda url, p: FakeResp(payload=data))
    out = server.search_papers("t", sources=["semantic_scholar"])
    p = out["results"]["semantic_scholar"][0]
    assert p["arxiv_id"] == "2001.00001" and p["readable_here"] and p["tldr"] == "short"
    assert p["open_access_pdf"] == "https://example.org/t.pdf"
