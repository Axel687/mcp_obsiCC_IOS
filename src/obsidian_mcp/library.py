"""Find and read books and research papers from legal, open sources.

Books:
- Project Gutenberg (public-domain books, full text), through its official OPDS search.
- Open Library (catalogue of millions of books; tells whether a free scan exists, or a
  digital copy can be borrowed by the user on openlibrary.org).
- Internet Archive (texts): only public-domain library scans made by the Archive itself
  (published 95+ years ago, not lending-restricted, not user uploads) are read here.

Papers:
- arXiv (open-access preprints, full text from the PDF).
- Semantic Scholar (catalogue of 200M+ papers, with a link to a legal open-access PDF when
  one exists). Works without a key; an optional free key in ``OBSIDIAN_S2_API_KEY`` avoids
  the shared rate limit.

Only openly licensed or public-domain text is ever downloaded. A lending-restricted
Internet Archive item is refused: its borrow link is returned so the user borrows it
themselves. No shadow library (Z-Library, Anna's Archive, LibGen, Sci-Hub...) is used.
"""

from __future__ import annotations

import io
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from typing import Any
from urllib.parse import quote

import requests
from pypdf import PdfReader

USER_AGENT = "obsidian-mcp/0.2 (personal research assistant; open sources only)"
TIMEOUT = 30
MAX_RESULTS = 25
MAX_DOWNLOAD = 40 * 1024 * 1024  # bytes
DEFAULT_CHARS = 20_000
MAX_CHARS = 60_000
S2_KEY_ENV = "OBSIDIAN_S2_API_KEY"

BOOK_SOURCES = ("gutenberg", "openlibrary", "archive")
PAPER_SOURCES = ("arxiv", "semantic_scholar")

_GUTENBERG = "https://www.gutenberg.org"
_OPENLIBRARY = "https://openlibrary.org"
_ARCHIVE = "https://archive.org"
_ARXIV_API = "https://export.arxiv.org/api/query"
_S2_API = "https://api.semanticscholar.org/graph/v1"

_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV_NS = "{http://arxiv.org/schemas/atom}"
_OPENSEARCH = "{http://a9.com/-/spec/opensearch/1.1/}"

_ARXIV_ID_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf|html)/|arxiv:)?"
    r"(?P<id>\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?(?:\.pdf)?/?$",
    re.IGNORECASE,
)
_GUTENBERG_ID_RE = re.compile(r"(?:gutenberg\.org/(?:ebooks|cache/epub|files)/)?(\d{1,6})\b")
_ARCHIVE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_LANG_RE = re.compile(r"^[a-z]{2}$")
# Internet Archive collections left out: mass scans of books whose copyright status is
# contested (many are still in copyright), so they are not a safe "open" source.
_EXCLUDED_COLLECTIONS = ("digitallibraryindia",)


def pd_cutoff_year() -> int:
    """Last publication year in the US public domain (works enter it after 95 years)."""
    return time.gmtime().tm_year - 96


class LibraryError(Exception):
    pass


# -- HTTP ----------------------------------------------------------------------------


def _get(url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
         what: str = "the source") -> requests.Response:
    try:
        resp = requests.get(
            url,
            params={k: v for k, v in (params or {}).items() if v is not None},
            headers={"User-Agent": USER_AGENT, **(headers or {})},
            timeout=TIMEOUT,
            stream=True,
        )
    except requests.RequestException as exc:
        raise LibraryError(f"could not reach {what} ({exc.__class__.__name__})") from None
    return resp


def _body(resp: requests.Response, what: str) -> bytes:
    size = int(resp.headers.get("Content-Length") or 0)
    if size > MAX_DOWNLOAD:
        raise LibraryError(f"{what} is too large to read here ({size // 1_000_000} MB)")
    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_content(64 * 1024):
        total += len(chunk)
        if total > MAX_DOWNLOAD:
            raise LibraryError(f"{what} is too large to read here (over {MAX_DOWNLOAD // 1_000_000} MB)")
        chunks.append(chunk)
    return b"".join(chunks)


def _json(resp: requests.Response, what: str) -> Any:
    if resp.status_code != 200:
        raise LibraryError(f"{what} answered HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError:
        raise LibraryError(f"{what} sent an unreadable answer") from None


class _Throttle:
    """Keep a minimum delay between calls (arXiv asks for one request every 3 s)."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._last = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            delay = self._last + self.seconds - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._last = time.monotonic()


_arxiv_throttle = _Throttle(3.0)


def _clamp(n: int, low: int, high: int) -> int:
    return max(low, min(int(n), high))


def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


# -- book search ---------------------------------------------------------------------


def search_gutenberg(query: str, max_results: int, language: str | None) -> list[dict[str, Any]]:
    q = query.strip() + (f" l.{language}" if language else "")
    resp = _get(f"{_GUTENBERG}/ebooks/search.opds/", {"query": q, "sort_order": "downloads"},
                what="Project Gutenberg")
    if resp.status_code != 200:
        raise LibraryError(f"Project Gutenberg answered HTTP {resp.status_code}")
    try:
        root = ET.fromstring(_body(resp, "Gutenberg results"))
    except ET.ParseError:
        raise LibraryError("Project Gutenberg sent an unreadable answer") from None
    out: list[dict[str, Any]] = []
    for entry in root.findall(f"{_ATOM}entry"):
        m = re.search(r"/ebooks/(\d+)\.opds$", entry.findtext(f"{_ATOM}id") or "")
        if not m:  # "Authors" / "Subjects" sub-sections, not books
            continue
        book_id = m.group(1)
        out.append({
            "source": "gutenberg",
            "id": book_id,
            "title": _clean(entry.findtext(f"{_ATOM}title")),
            "authors": [a for a in [_clean(entry.findtext(f"{_ATOM}content"))] if a],
            "access": "public_domain",
            "readable_here": True,
            "url": f"{_GUTENBERG}/ebooks/{book_id}",
        })
        if len(out) >= max_results:
            break
    return out


_OL_FIELDS = (
    "key,title,author_name,first_publish_year,language,ebook_access,ia,"
    "id_project_gutenberg,lending_identifier_s,edition_count"
)
_OL_LANG = {"fr": "fre", "en": "eng", "de": "ger", "es": "spa", "it": "ita", "pt": "por",
            "nl": "dut", "da": "dan", "ru": "rus", "la": "lat", "el": "gre"}


def search_openlibrary(query: str, max_results: int, language: str | None) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"q": query.strip(), "limit": max_results, "fields": _OL_FIELDS}
    if language:
        params["language"] = _OL_LANG.get(language, language)
    data = _json(_get(f"{_OPENLIBRARY}/search.json", params, what="Open Library"), "Open Library")
    out: list[dict[str, Any]] = []
    for doc in data.get("docs") or []:
        access = doc.get("ebook_access") or "no_ebook"
        item: dict[str, Any] = {
            "source": "openlibrary",
            "id": (doc.get("key") or "").rsplit("/", 1)[-1],
            "title": doc.get("title", ""),
            "authors": doc.get("author_name") or [],
            "year": doc.get("first_publish_year"),
            "languages": doc.get("language") or [],
            "editions": doc.get("edition_count"),
            "access": access,  # public, borrowable, printdisabled or no_ebook
            "url": f"{_OPENLIBRARY}{doc.get('key', '')}",
            "readable_here": False,
        }
        gutenberg = doc.get("id_project_gutenberg") or []
        if gutenberg:
            item["gutenberg_id"] = gutenberg[0]
            item["readable_here"] = True
        if access == "public" and doc.get("ia"):
            item["archive_id"] = doc["ia"][0]
            item["readable_here"] = True
        elif access == "borrowable" and doc.get("lending_identifier_s"):
            item["borrow_url"] = f"{_ARCHIVE}/details/{doc['lending_identifier_s']}"
        out.append(item)
    return out


def search_archive(query: str, max_results: int, language: str | None) -> list[dict[str, Any]]:
    q = (f"({query.strip()}) AND mediatype:texts AND NOT access-restricted-item:true"
         f" AND NOT collection:({' OR '.join(_EXCLUDED_COLLECTIONS)})"
         # Anyone can upload to the Internet Archive, and uploaders' licence fields are
         # unreliable: keep only books the Archive scanned itself from library
         # collections and old enough to be in the public domain.
         f" AND year:[1000 TO {pd_cutoff_year()}] AND scanningcenter:*")
    if language:
        q += f" AND language:({_OL_LANG.get(language, language)} OR {language})"
    params = [
        ("q", q), ("rows", str(max_results)), ("output", "json"), ("sort[]", "downloads desc"),
        *[("fl[]", f) for f in ("identifier", "title", "creator", "year", "language", "downloads")],
    ]
    try:
        resp = requests.get(f"{_ARCHIVE}/advancedsearch.php", params=params,
                            headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise LibraryError(f"could not reach the Internet Archive ({exc.__class__.__name__})") from None
    data = _json(resp, "the Internet Archive")
    out: list[dict[str, Any]] = []
    for doc in (data.get("response") or {}).get("docs") or []:
        creator = doc.get("creator") or []
        langs = doc.get("language") or []
        out.append({
            "source": "archive",
            "id": doc.get("identifier", ""),
            "title": doc.get("title", ""),
            "authors": [creator] if isinstance(creator, str) else creator,
            "year": doc.get("year"),
            "languages": [langs] if isinstance(langs, str) else langs,
            "downloads": doc.get("downloads"),
            "access": "public_domain",
            "readable_here": True,
            "url": f"{_ARCHIVE}/details/{doc.get('identifier', '')}",
        })
    return out


_BOOK_SEARCHERS = {
    "gutenberg": search_gutenberg,
    "openlibrary": search_openlibrary,
    "archive": search_archive,
}


def search_books(query: str, sources: list[str] | None = None, max_results: int = 8,
                 language: str | None = None) -> dict[str, Any]:
    if not query.strip():
        raise LibraryError("give a query (title, author, subject...)")
    chosen = list(sources or BOOK_SOURCES)
    unknown = [s for s in chosen if s not in BOOK_SOURCES]
    if unknown:
        raise LibraryError(f"unknown source(s) {unknown}; choose among {list(BOOK_SOURCES)}")
    if language is not None and not _LANG_RE.match(language):
        raise LibraryError('language must be a two-letter code like "fr" or "en"')
    n = _clamp(max_results, 1, MAX_RESULTS)
    results: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for name in chosen:
        try:
            results[name] = _BOOK_SEARCHERS[name](query, n, language)
        except LibraryError as exc:
            errors[name] = str(exc)
    if errors and not results:
        raise LibraryError("; ".join(f"{k}: {v}" for k, v in errors.items()))
    return {"results": results, "errors": errors}


# -- book reading --------------------------------------------------------------------

_cache: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
_CACHE_SIZE = 6
_cache_lock = threading.Lock()


def _cached(key: tuple[str, str], load: Any) -> dict[str, Any]:
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    doc = load()
    with _cache_lock:
        _cache[key] = doc
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return doc


_START_RE = re.compile(r"\*\*\*\s*START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK[^\n]*\n", re.I)
_END_RE = re.compile(r"\*\*\*\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK", re.I)


def _gutenberg_id(value: str) -> str:
    m = _GUTENBERG_ID_RE.search(value.strip())
    if not m:
        raise LibraryError(f"not a Project Gutenberg book id or link: {value!r}")
    return m.group(1)


def _load_gutenberg(book_id: str) -> dict[str, Any]:
    resp = _get(f"{_GUTENBERG}/cache/epub/{book_id}/pg{book_id}.txt", what="Project Gutenberg")
    if resp.status_code == 404:
        raise LibraryError(f"no plain-text file for Gutenberg book {book_id}")
    if resp.status_code != 200:
        raise LibraryError(f"Project Gutenberg answered HTTP {resp.status_code}")
    raw = _body(resp, "this book").decode("utf-8", errors="replace").replace("\r\n", "\n")
    title = ""
    m = re.search(r"^Title:\s*(.+)$", raw, re.M)
    if m:
        title = m.group(1).strip()
    author = ""
    m = re.search(r"^Author:\s*(.+)$", raw, re.M)
    if m:
        author = m.group(1).strip()
    start = _START_RE.search(raw)
    end = _END_RE.search(raw)
    text = raw[start.end() if start else 0: end.start() if end else len(raw)].strip()
    return {"title": title, "authors": [author] if author else [], "text": text,
            "url": f"{_GUTENBERG}/ebooks/{book_id}", "license": "public domain (Project Gutenberg)"}


def _year(value: Any) -> int | None:
    m = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", str(value or ""))
    return int(m.group(1)) if m else None


def _load_archive(identifier: str, public_scan: bool = False) -> dict[str, Any]:
    """Read an Internet Archive text. `public_scan`: Open Library flagged it as public."""
    if not _ARCHIVE_ID_RE.match(identifier):
        raise LibraryError(f"not an Internet Archive identifier: {identifier!r}")
    meta = _json(_get(f"{_ARCHIVE}/metadata/{identifier}", what="the Internet Archive"),
                 "the Internet Archive")
    md = meta.get("metadata") or {}
    if not md:
        raise LibraryError(f"no Internet Archive item called {identifier!r}")
    details = f"{_ARCHIVE}/details/{identifier}"
    if str(md.get("access-restricted-item", "")).lower() == "true":
        raise LibraryError(
            f"this item is lending-only: it cannot be read here. Borrow it yourself at {details}"
        )
    collections = md.get("collection") or []
    collections = [collections] if isinstance(collections, str) else collections
    if any(c in _EXCLUDED_COLLECTIONS for c in collections):
        raise LibraryError(
            "this item comes from a collection whose copyright status is uncertain, so it is "
            f"not read here; see {details}"
        )
    year = _year(md.get("year") or md.get("date"))
    if not public_scan and (
        not md.get("scanningcenter") or year is None or year > pd_cutoff_year()
    ):
        raise LibraryError(
            "only public-domain library scans (published by "
            f"{pd_cutoff_year()}) are read from the Internet Archive; see {details}"
        )
    if md.get("mediatype") != "texts":
        raise LibraryError(f"{identifier!r} is not a text item")
    files = [f.get("name", "") for f in meta.get("files") or []]
    txt = next((f for f in files if f.endswith("_djvu.txt")), None) or next(
        (f for f in files if f.endswith(".txt")), None)
    if not txt:
        raise LibraryError(f"no plain-text version of this item; open it at {details}")
    resp = _get(f"{_ARCHIVE}/download/{identifier}/{quote(txt)}", what="the Internet Archive")
    if resp.status_code != 200:
        raise LibraryError(f"the Internet Archive answered HTTP {resp.status_code}")
    text = _body(resp, "this item").decode("utf-8", errors="replace")
    creator = md.get("creator") or []
    return {
        "title": md.get("title", ""),
        "authors": [creator] if isinstance(creator, str) else creator,
        "year": md.get("year") or md.get("date"),
        "text": text.strip(),
        "url": details,
        "license": "presumed public domain (library scan dated by the Internet Archive)",
        "note": "Text from OCR: expect scanning errors.",
    }


def _load_openlibrary(work_id: str) -> tuple[str, str]:
    """Map an Open Library work to a readable copy: (source, id). An "archive" copy is
    one Open Library itself lists as a public scan."""
    wid = work_id.strip().rsplit("/", 1)[-1]
    if not re.match(r"^OL\d+[WM]$", wid):
        raise LibraryError(f"not an Open Library work id: {work_id!r}")
    data = _json(_get(f"{_OPENLIBRARY}/search.json",
                      {"q": f"key:/works/{wid}" if wid.endswith("W") else f"edition_key:{wid}",
                       "fields": _OL_FIELDS}, what="Open Library"), "Open Library")
    docs = data.get("docs") or []
    if not docs:
        raise LibraryError(f"Open Library has no work {wid}")
    doc = docs[0]
    if doc.get("id_project_gutenberg"):
        return "gutenberg", doc["id_project_gutenberg"][0]
    if doc.get("ebook_access") == "public" and doc.get("ia"):
        return "archive", doc["ia"][0]
    if doc.get("ebook_access") == "borrowable" and doc.get("lending_identifier_s"):
        raise LibraryError(
            "this book is only borrowable: it cannot be read here. Borrow it yourself at "
            f"{_ARCHIVE}/details/{doc['lending_identifier_s']}"
        )
    raise LibraryError("no free digital copy of this book on Open Library")


def _page(doc: dict[str, Any], offset: int, max_chars: int, find: str | None) -> dict[str, Any]:
    text = doc["text"]
    total = len(text)
    start = max(0, int(offset))
    found_at = None
    if find:
        idx = text.lower().find(find.lower(), start)
        if idx < 0:
            raise LibraryError(f"{find!r} not found after offset {start}")
        found_at = idx
        start = max(0, idx - 500)
    size = _clamp(max_chars, 500, MAX_CHARS)
    chunk = text[start:start + size]
    end = start + len(chunk)
    out = {k: v for k, v in doc.items() if k != "text"}
    out.update({
        "total_chars": total,
        "offset": start,
        "next_offset": end if end < total else None,
        "text": chunk,
    })
    if found_at is not None:
        out["found_at"] = found_at
    return out


def read_book(source: str, book_id: str, offset: int = 0, max_chars: int = DEFAULT_CHARS,
              find: str | None = None) -> dict[str, Any]:
    public_scan = False
    if source == "openlibrary":
        source, book_id = _load_openlibrary(book_id)
        public_scan = source == "archive"
    if source == "gutenberg":
        gid = _gutenberg_id(book_id)
        doc = _cached(("gutenberg", gid), lambda: _load_gutenberg(gid))
    elif source == "archive":
        aid = book_id.strip().rstrip("/").rsplit("/", 1)[-1]
        doc = _cached(("archive", aid), lambda: _load_archive(aid, public_scan))
    else:
        raise LibraryError(f"source must be one of {list(BOOK_SOURCES)}")
    return {"source": source, **_page(doc, offset, max_chars, find)}


# -- paper search --------------------------------------------------------------------


_STOPWORDS = set(
    "a an and are as at be by for from how in is it of on or that the to was what when where "
    "which who why with you your all can do does not this we our le la les un une des de du "
    "et ou en au aux pour par sur dans est que qui".split()
)


def _arxiv_query(query: str) -> str:
    """Field prefixes (ti:, au:, abs:, cat:...) pass through; plain words are ANDed."""
    q = query.strip()
    if re.search(r"\b(?:ti|au|abs|cat|all|co|jr|id|rn):", q):
        return q
    words = [w for w in re.findall(r"[\w\-]+", q) if w.lower() not in _STOPWORDS]
    return " AND ".join(f"all:{w}" for w in words) or f"all:{q}"


def search_arxiv(query: str, max_results: int, sort: str, year_from: int | None) -> list[dict[str, Any]]:
    search = _arxiv_query(query)
    if year_from:
        search = f"({search}) AND submittedDate:[{year_from}01010000 TO 300001010000]"
    _arxiv_throttle.wait()
    resp = _get(_ARXIV_API, {
        "search_query": search,
        "max_results": max_results,
        "sortBy": {"relevance": "relevance", "date": "submittedDate"}[sort],
        "sortOrder": "descending",
    }, what="arXiv")
    if resp.status_code != 200:
        raise LibraryError(f"arXiv answered HTTP {resp.status_code}")
    try:
        root = ET.fromstring(_body(resp, "arXiv results"))
    except ET.ParseError:
        raise LibraryError("arXiv sent an unreadable answer") from None
    out: list[dict[str, Any]] = []
    for e in root.findall(f"{_ATOM}entry"):
        abs_url = (e.findtext(f"{_ATOM}id") or "").strip()
        m = _ARXIV_ID_RE.search(abs_url)
        if not m:
            continue
        arxiv_id = m.group("id")
        cat = e.find(f"{_ARXIV_NS}primary_category")
        out.append({
            "source": "arxiv",
            "id": arxiv_id,
            "title": _clean(e.findtext(f"{_ATOM}title")),
            "authors": [_clean(a.findtext(f"{_ATOM}name")) for a in e.findall(f"{_ATOM}author")],
            "published": (e.findtext(f"{_ATOM}published") or "")[:10],
            "updated": (e.findtext(f"{_ATOM}updated") or "")[:10],
            "category": cat.get("term") if cat is not None else None,
            "abstract": _clean(e.findtext(f"{_ATOM}summary")),
            "url": f"https://arxiv.org/abs/{arxiv_id}",
            "pdf_url": f"https://arxiv.org/pdf/{arxiv_id}",
            "readable_here": True,
        })
    return out


_S2_FIELDS = ("title,authors,year,venue,abstract,citationCount,isOpenAccess,openAccessPdf,"
              "externalIds,url,tldr")


def search_semantic_scholar(query: str, max_results: int, sort: str,
                            year_from: int | None) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"query": query.strip(), "limit": max_results, "fields": _S2_FIELDS}
    if year_from:
        params["year"] = f"{year_from}-"
    headers = {}
    key = os.environ.get(S2_KEY_ENV, "").strip()
    if key:
        headers["x-api-key"] = key
    for attempt in range(3):
        resp = _get(f"{_S2_API}/paper/search", params, headers, what="Semantic Scholar")
        if resp.status_code != 429:
            break
        time.sleep(1.5 * (attempt + 1))
    if resp.status_code == 429:
        hint = "" if key else f" (a free key in {S2_KEY_ENV} avoids the shared limit)"
        raise LibraryError(f"Semantic Scholar is rate-limiting; try again in a minute{hint}")
    data = _json(resp, "Semantic Scholar")
    papers = data.get("data") or []
    if sort == "date":
        papers.sort(key=lambda p: p.get("year") or 0, reverse=True)
    out: list[dict[str, Any]] = []
    for p in papers:
        ids = p.get("externalIds") or {}
        pdf = (p.get("openAccessPdf") or {}).get("url") or None
        item: dict[str, Any] = {
            "source": "semantic_scholar",
            "id": p.get("paperId", ""),
            "title": p.get("title", ""),
            "authors": [a.get("name", "") for a in p.get("authors") or []],
            "year": p.get("year"),
            "venue": p.get("venue") or None,
            "citations": p.get("citationCount"),
            "tldr": (p.get("tldr") or {}).get("text"),
            "abstract": p.get("abstract"),
            "doi": ids.get("DOI"),
            "url": p.get("url"),
            "open_access_pdf": pdf,
            "readable_here": bool(ids.get("ArXiv")),
        }
        if ids.get("ArXiv"):
            item["arxiv_id"] = ids["ArXiv"]
        out.append(item)
    return out


_PAPER_SEARCHERS = {"arxiv": search_arxiv, "semantic_scholar": search_semantic_scholar}


def search_papers(query: str, sources: list[str] | None = None, max_results: int = 8,
                  sort: str = "relevance", year_from: int | None = None) -> dict[str, Any]:
    if not query.strip():
        raise LibraryError("give a query (topic, title, author...)")
    chosen = list(sources or PAPER_SOURCES)
    unknown = [s for s in chosen if s not in PAPER_SOURCES]
    if unknown:
        raise LibraryError(f"unknown source(s) {unknown}; choose among {list(PAPER_SOURCES)}")
    if sort not in ("relevance", "date"):
        raise LibraryError('sort must be "relevance" or "date"')
    if year_from is not None and not 1900 <= int(year_from) <= 2100:
        raise LibraryError("year_from must be a year like 2020")
    n = _clamp(max_results, 1, MAX_RESULTS)
    results: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for name in chosen:
        try:
            results[name] = _PAPER_SEARCHERS[name](query, n, sort, year_from)
        except LibraryError as exc:
            errors[name] = str(exc)
    if errors and not results:
        raise LibraryError("; ".join(f"{k}: {v}" for k, v in errors.items()))
    return {"results": results, "errors": errors}


# -- paper reading -------------------------------------------------------------------


def arxiv_id(value: str) -> str:
    m = _ARXIV_ID_RE.search(value.strip())
    if not m:
        raise LibraryError(f"not an arXiv id or link: {value!r}")
    return m.group("id")


def _load_arxiv(aid: str) -> dict[str, Any]:
    _arxiv_throttle.wait()
    resp = _get(f"https://arxiv.org/pdf/{aid}", what="arXiv")
    if resp.status_code == 404:
        raise LibraryError(f"no arXiv paper {aid}")
    if resp.status_code != 200:
        raise LibraryError(f"arXiv answered HTTP {resp.status_code}")
    data = _body(resp, "this paper")
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = []
        for i, page in enumerate(reader.pages, start=1):
            try:
                pages.append(f"--- page {i} ---\n{page.extract_text() or ''}")
            except Exception:  # pypdf can raise on malformed pages
                pages.append(f"--- page {i} ---\n[page could not be extracted]")
    except Exception as exc:
        raise LibraryError(f"could not read the PDF ({exc.__class__.__name__})") from None
    title = ""
    try:
        meta = search_arxiv(f"id:{aid}", 1, "relevance", None)
        title = meta[0]["title"] if meta else ""
        authors = meta[0]["authors"] if meta else []
    except LibraryError:
        authors = []
    return {
        "id": aid,
        "title": title,
        "authors": authors,
        "page_count": len(pages),
        "text": "\n\n".join(pages),
        "url": f"https://arxiv.org/abs/{aid}",
        "license": "arXiv (open access; see the paper's licence on its page)",
        "note": "Text extracted from the PDF: formulas and tables may be garbled.",
    }


def read_paper(paper: str, offset: int = 0, max_chars: int = DEFAULT_CHARS,
               find: str | None = None) -> dict[str, Any]:
    aid = arxiv_id(paper)
    doc = _cached(("arxiv", aid), lambda: _load_arxiv(aid))
    return {"source": "arxiv", **_page(doc, offset, max_chars, find)}
