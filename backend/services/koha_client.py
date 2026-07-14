"""
Asynchronous Koha REST API client.

Responsibilities
----------------
* Authenticate against Koha (OAuth2 client-credentials or API-key basic auth).
* Search bibliographic records via the public REST API (`/api/v1/biblios` and
  `/api/v1/search` style endpoints), with query-param mapping, pagination,
  timeouts and retry/back-off.
* Retrieve item-level availability for a biblio.
* Normalise raw Koha payloads into `BookRecord` objects.

The client NEVER fabricates data. Every returned field originates from Koha.
It is defensive about Koha version differences: different Koha releases expose
slightly different field names, so normalisation checks several candidates.

Reference: https://api.koha-community.org/  (Koha REST API v1)
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from config import Settings
from models.schemas import Availability, BookRecord, SearchQuery
from utils.logging_config import get_logger

logger = get_logger("koha_client")

# Filler words removed before building a catalogue search query. Removing these
# leaves the salient content terms, so a long descriptive request such as
# "a first-hand account of an RBI Governor's journey ..." reduces to the words
# that actually discriminate records (RBI, Governor, Reserve, Bank, ...).
_STOPWORDS = {
    "a", "an", "the", "of", "to", "from", "in", "on", "for", "and", "or", "nor",
    "that", "with", "his", "her", "their", "its", "by", "as", "at", "is", "are",
    "was", "were", "be", "been", "being", "this", "these", "those", "i", "you",
    "we", "they", "it", "he", "she", "me", "my", "our", "your", "about", "into",
    "during", "including", "include", "such", "any", "some", "more", "most",
    "other", "want", "wants", "wanted", "need", "needs", "looking", "look", "find",
    "finding", "search", "searching", "see", "show", "provide", "provides",
    "providing", "account", "accounts", "journey", "journeys", "experience",
    "experiences", "reflection", "reflections", "first", "hand", "book", "books",
    "title", "titles", "novel", "read", "reading", "please", "would", "like",
    "can", "could", "should", "leading", "lead", "led", "who", "what", "which",
    "where", "when", "how", "do", "does", "did", "have", "has", "had", "not",
    "no", "yes", "up", "out", "over", "under", "between", "also", "well",
    "represented", "specific", "criteria", "matches", "match", "matching",
    "records", "record", "catalog", "catalogue", "library", "relevant",
    "details", "detail", "give", "get", "there", "am", "will",
}


class KohaError(Exception):
    """Base error for Koha client problems."""


class KohaAuthError(KohaError):
    """Authentication with Koha failed."""


class KohaUnavailableError(KohaError):
    """Koha could not be reached (network/timeout/5xx after retries)."""


class KohaClient:
    """Thin async wrapper around the Koha REST API."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._token: Optional[str] = None
        self._token_expiry: float = 0.0
        self._client = httpx.AsyncClient(
            base_url=settings.koha_api_url,
            timeout=settings.koha_timeout_seconds,
            verify=settings.koha_verify_ssl,
            headers={"Accept": "application/json"},
        )
        # Separate, unauthenticated client for the public OPAC search engine
        # (opac-search.pl RSS feed). This is what indexes subjects/keywords.
        self._opac = httpx.AsyncClient(
            base_url=settings.koha_opac_url,
            timeout=settings.koha_timeout_seconds,
            verify=settings.koha_verify_ssl,
        )
        self._auth_lock = asyncio.Lock()
        # Bound how many record-detail fetches hit Koha at once.
        self._detail_sem = asyncio.Semaphore(
            max(1, getattr(settings, "koha_detail_concurrency", 6))
        )

    async def aclose(self) -> None:
        await self._client.aclose()
        await self._opac.aclose()

    # ------------------------------------------------------------------ #
    # Authentication
    # ------------------------------------------------------------------ #
    async def _auth_headers(self) -> Dict[str, str]:
        """Return the auth headers appropriate for the configured method."""
        method = self.settings.koha_auth_method
        if method == "none":
            return {}
        if method == "apikey":
            # Koha accepts client_id/secret as HTTP Basic for the REST API.
            if not (self.settings.koha_client_id and self.settings.koha_client_secret):
                # Fall back to a bearer API key header if provided.
                if self.settings.koha_api_key:
                    return {"Authorization": f"Bearer {self.settings.koha_api_key}"}
                raise KohaAuthError("Koha API key / client credentials not configured")
            token = httpx.BasicAuth(
                self.settings.koha_client_id, self.settings.koha_client_secret
            )
            # Build the header value manually (BasicAuth is normally applied per-request).
            import base64

            raw = f"{self.settings.koha_client_id}:{self.settings.koha_client_secret}"
            encoded = base64.b64encode(raw.encode()).decode()
            return {"Authorization": f"Basic {encoded}"}
        if method == "oauth":
            token = await self._get_oauth_token()
            return {"Authorization": f"Bearer {token}"}
        return {}

    async def _get_oauth_token(self) -> str:
        """OAuth2 client-credentials grant against Koha's /oauth/token endpoint."""
        async with self._auth_lock:
            if self._token and time.monotonic() < self._token_expiry - 30:
                return self._token
            if not (self.settings.koha_client_id and self.settings.koha_client_secret):
                raise KohaAuthError("OAuth client_id/client_secret not configured")
            data = {
                "grant_type": "client_credentials",
                "client_id": self.settings.koha_client_id,
                "client_secret": self.settings.koha_client_secret,
            }
            try:
                resp = await self._client.post("/oauth/token", data=data)
            except httpx.HTTPError as exc:  # pragma: no cover - network
                raise KohaUnavailableError(f"OAuth request failed: {exc}") from exc
            if resp.status_code != 200:
                raise KohaAuthError(
                    f"OAuth token request failed: {resp.status_code} {resp.text[:200]}"
                )
            payload = resp.json()
            self._token = payload["access_token"]
            self._token_expiry = time.monotonic() + int(payload.get("expires_in", 3600))
            return self._token

    # ------------------------------------------------------------------ #
    # Core request helper with retry / back-off
    # ------------------------------------------------------------------ #
    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> httpx.Response:
        """Perform an authenticated request with retries on transient failures."""
        headers = await self._auth_headers()
        if extra_headers:
            headers.update(extra_headers)

        last_exc: Optional[Exception] = None
        for attempt in range(1, self.settings.koha_max_retries + 1):
            started = time.perf_counter()
            try:
                resp = await self._client.request(
                    method, path, params=params, headers=headers
                )
                elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
                logger.info(
                    "koha_request",
                    extra={
                        "method": method,
                        "path": path,
                        "status": resp.status_code,
                        "elapsed_ms": elapsed_ms,
                        "attempt": attempt,
                    },
                )
                if resp.status_code in (401, 403):
                    # Token might have expired; clear and retry once.
                    self._token = None
                    if attempt < self.settings.koha_max_retries:
                        headers = await self._auth_headers()
                        continue
                    raise KohaAuthError(f"Koha auth failed: {resp.status_code}")
                # Some Koha versions forbid embedding items on the collection
                # search endpoint. Keep the embed header (it works — and returns
                # availability — on versions that allow it) but transparently
                # retry once WITHOUT it when a version rejects it.
                if (
                    resp.status_code == 400
                    and any(k.lower() == "x-koha-embed" for k in headers)
                    and "Embedding objects is not allowed" in resp.text
                ):
                    headers = {
                        k: v for k, v in headers.items() if k.lower() != "x-koha-embed"
                    }
                    if attempt < self.settings.koha_max_retries:
                        continue
                if resp.status_code >= 500:
                    raise KohaUnavailableError(f"Koha 5xx: {resp.status_code}")
                return resp
            except (httpx.TimeoutException, httpx.TransportError, KohaUnavailableError) as exc:
                last_exc = exc
                backoff = self.settings.koha_retry_backoff_seconds * (2 ** (attempt - 1))
                logger.warning(
                    "koha_retry",
                    extra={"path": path, "attempt": attempt, "error": str(exc)},
                )
                if attempt < self.settings.koha_max_retries:
                    await asyncio.sleep(backoff)
        raise KohaUnavailableError(f"Koha unreachable after retries: {last_exc}")

    # ------------------------------------------------------------------ #
    # Public operations
    # ------------------------------------------------------------------ #
    async def ping(self) -> bool:
        """Cheap reachability check used by the health endpoint."""
        try:
            resp = await self._request("GET", "/biblios", params={"_per_page": 1})
            return resp.status_code < 500
        except KohaError:
            return False

    def _build_search_params(self, query: SearchQuery, page: int) -> Dict[str, Any]:
        """
        Translate a structured SearchQuery into Koha REST query parameters.

        IMPORTANT: the Koha REST `/biblios` collection endpoint only supports
        querying *biblio-table columns* (title, author, isbn, copyright_date...)
        via its `q` DSL. It is NOT the full-text catalog search engine, so
        fields like `subject` or `keyword` are not valid there and cause a 500.

        To work on every Koha version (Zebra or Elasticsearch) without relying
        on the search engine, we:
          * query `title` / `author` / `isbn` directly when supplied, and
          * fold subject / keyword / publisher / free-text terms into an OR
            match across `title` and `author`.
        Combined with `_match=contains` this does substring matching.
        """
        import json

        clauses: List[Dict[str, Any]] = []

        if query.title:
            clauses.append({"title": query.title})
        if query.author:
            clauses.append({"author": query.author})
        if query.isbn:
            clauses.append({"isbn": query.isbn})

        # Terms that have no dedicated biblio column -> OR across title + author.
        general_terms = [
            t for t in (query.subject, query.keywords, query.publisher, query.freetext)
            if t
        ]
        for term in general_terms:
            clauses.append({"-or": [{"title": term}, {"author": term}]})

        # Publication-year range maps onto the biblio copyright_date column.
        f = query.filters
        if f.publication_year_min is not None:
            clauses.append({"copyright_date": {">=": str(f.publication_year_min)}})
        if f.publication_year_max is not None:
            clauses.append({"copyright_date": {"<=": str(f.publication_year_max)}})

        params: Dict[str, Any] = {
            "_page": page,
            "_per_page": self.settings.koha_page_size,
            "_match": "contains",
        }
        if clauses:
            params["q"] = json.dumps({"-and": clauses} if len(clauses) > 1 else clauses[0])
        return params

    async def search_biblios(
        self, query: SearchQuery, page: int = 1
    ) -> List[BookRecord]:
        """
        Primary search entrypoint.

        Strategy:
          1. If enabled, query Koha's full catalog SEARCH ENGINE (the same
             index the OPAC search box uses). This gives real subject/keyword
             recall — "books on machine learning" finds books even when the
             title doesn't contain those words.
          2. If the search engine returns nothing (e.g. a just-added record not
             yet indexed by Zebra) or errors, fall back to the live-database
             /biblios title/author search so freshly catalogued items are still
             findable immediately.
        """
        if self.settings.koha_use_search_engine:
            try:
                results = await self.search_via_opac(query, page)
                if results:
                    return results
            except KohaError as exc:
                logger.warning("opac_search_fallback", extra={"error": str(exc)})
        return await self._search_biblios_db(query, page)

    def _salient_terms(self, query: SearchQuery, limit: int = 8) -> List[str]:
        """
        Reduce the request to its salient content keywords for the OPAC search
        engine. Koha's keyword index spans title, author, subject and notes, so
        matching on the discriminating words gives subject/topic recall. Filler
        words are dropped and the list is capped so a long, descriptive request
        does not over-constrain the (AND-by-default) search into zero results.
        """
        import re as _re

        if query.isbn:
            return [query.isbn]
        raw = " ".join(
            v.strip()
            for v in (
                query.title, query.author, query.subject,
                query.publisher, query.keywords, query.freetext,
            )
            if v
        )
        terms, seen = [], set()
        for tok in _re.findall(r"[A-Za-z0-9][A-Za-z0-9'&-]*", raw):
            low = tok.lower()
            if len(low) < 3 or low in _STOPWORDS or low in seen:
                continue
            seen.add(low)
            terms.append(tok)
            if len(terms) >= limit:
                break
        return terms

    async def _opac_ids(self, q: str) -> List[int]:
        """Run one OPAC search-engine query and return matching biblionumbers."""
        import re as _re

        params = {"q": q, "format": "rss2", "count": self.settings.koha_page_size}
        try:
            resp = await self._opac.get(self.settings.koha_opac_search_path, params=params)
        except httpx.HTTPError as exc:
            raise KohaUnavailableError(f"OPAC search failed: {exc}") from exc
        if resp.status_code >= 500:
            raise KohaUnavailableError(f"OPAC search 5xx: {resp.status_code}")
        if resp.status_code >= 400:
            return []
        ids, seen = [], set()
        for m in _re.finditer(r"biblionumber=(\d+)", resp.text):
            bn = int(m.group(1))
            if bn not in seen:
                seen.add(bn)
                ids.append(bn)
        return ids

    @staticmethod
    def _apply_local_filters(records: List[BookRecord], filters) -> List[BookRecord]:
        """Apply year / availability filters locally to search-engine results."""
        import re as _re

        def _year(rec: BookRecord) -> Optional[int]:
            if rec.publication_year:
                m = _re.search(r"\d{4}", rec.publication_year)
                if m:
                    return int(m.group())
            return None

        out = records
        if filters.publication_year_min is not None:
            out = [r for r in out if (_year(r) or 0) >= filters.publication_year_min]
        if filters.publication_year_max is not None:
            out = [r for r in out if (_year(r) or 9999) <= filters.publication_year_max]
        if filters.available_only:
            out = [r for r in out if r.availability.is_available]
        return out

    async def search_via_opac(
        self, query: SearchQuery, page: int = 1
    ) -> List[BookRecord]:
        """
        Query the public OPAC search engine (opac-search.pl RSS feed), extract
        the matching biblionumbers, then fetch full record detail via REST.
        No authentication required for the public OPAC search.
        """
        terms = self._salient_terms(query)
        if not terms:
            return []

        # Attempt 1: require all salient terms (AND) for precision on specific
        # queries. Attempt 2: relax to OR so long, descriptive requests—where no
        # single record contains every word—still surface relevant books, which
        # the search engine's relevance ranking then orders.
        biblionumbers = await self._opac_ids(" ".join(terms))
        if not biblionumbers and len(terms) > 1:
            biblionumbers = await self._opac_ids(" or ".join(terms))
        logger.info("opac_search", extra={"terms": terms, "hits": len(biblionumbers)})

        # Only fetch full detail for the top N hits, and do it concurrently
        # (bounded by a semaphore) instead of one-at-a-time.
        limited = biblionumbers[: getattr(self.settings, "koha_detail_limit", 8)]

        async def _fetch(bn: int) -> Optional[BookRecord]:
            async with self._detail_sem:
                try:
                    return await self.get_biblio(bn)
                except KohaError as exc:
                    logger.warning(
                        "opac_detail_fetch_failed",
                        extra={"biblionumber": bn, "error": str(exc)},
                    )
                    return None

        fetched = await asyncio.gather(*[_fetch(bn) for bn in limited])
        results = [r for r in fetched if r is not None]
        return self._apply_local_filters(results, query.filters)

    async def _search_biblios_db(
        self, query: SearchQuery, page: int = 1
    ) -> List[BookRecord]:
        """Live-database fallback search over /biblios (title/author/isbn)."""
        params = self._build_search_params(query, page)
        resp = await self._request(
            "GET",
            "/biblios",
            params=params,
            extra_headers={
                # Koha uses this header to embed related item availability.
                "x-koha-embed": "items,items.availability"
            },
        )
        if resp.status_code == 404:
            return []
        if resp.status_code >= 400:
            raise KohaError(f"Koha search error {resp.status_code}: {resp.text[:200]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise KohaError(f"Invalid JSON from Koha: {exc}") from exc

        records = data if isinstance(data, list) else data.get("results", [])
        results: List[BookRecord] = []
        for raw in records[: self.settings.koha_max_results]:
            try:
                results.append(self._normalise(raw))
            except Exception as exc:  # never let one bad record break the batch
                logger.warning("koha_normalise_failed", extra={"error": str(exc)})
        return self._apply_local_filters(results, query.filters)

    async def get_biblio(self, biblionumber: int) -> Optional[BookRecord]:
        """Fetch a single record plus real availability from the items endpoint."""
        # Fetch the biblio and its items in parallel (item embedding is blocked
        # on the biblios endpoint on some Koha builds, so we use the items
        # collection). Running both at once halves the per-record latency.
        resp, availability = await asyncio.gather(
            self._request("GET", f"/biblios/{biblionumber}"),
            self._fetch_availability(biblionumber),
        )
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise KohaError(f"Koha get_biblio error {resp.status_code}")
        record = self._normalise(resp.json())
        record.availability = availability
        return record

    @staticmethod
    def _is_set(value: Any) -> bool:
        """True if a Koha status flag (int/str) is a non-zero 'set' value."""
        if value in (None, "", 0, "0"):
            return False
        try:
            return int(value) != 0
        except (TypeError, ValueError):
            return bool(value)

    async def _fetch_availability(self, biblionumber: int) -> Availability:
        """
        Compute availability from GET /biblios/{id}/items.

        An item is counted AVAILABLE only when it is on the shelf: not currently
        checked out, and not flagged lost / withdrawn / not-for-loan.
        """
        try:
            resp = await self._request(
                "GET",
                f"/biblios/{biblionumber}/items",
                extra_headers={"x-koha-embed": "+strings"},
            )
        except KohaError:
            return Availability()
        if resp.status_code >= 400:
            return Availability()
        try:
            items = resp.json()
        except ValueError:
            return Availability()
        if not isinstance(items, list):
            return Availability()

        total = len(items)
        available = 0
        branches: List[str] = []
        call_number: Optional[str] = None
        for it in items:
            if not isinstance(it, dict):
                continue
            strings = it.get("_strings") or {}
            branch = (strings.get("home_library_id") or {}).get("str") or it.get(
                "home_library_id"
            )
            if branch and str(branch) not in branches:
                branches.append(str(branch))
            call_number = call_number or it.get("callnumber") or it.get("call_number")

            checked_out = bool(
                it.get("checkout")
                or it.get("checked_out_date")
                or it.get("checkouts_count")
            )
            blocked = (
                self._is_set(it.get("not_for_loan_status"))
                or self._is_set(it.get("lost_status"))
                or self._is_set(it.get("withdrawn"))
            )
            if not checked_out and not blocked:
                available += 1

        return Availability(
            total_items=total,
            available_items=available,
            call_number=call_number,
            branches=branches,
            is_available=available > 0,
        )

    # ------------------------------------------------------------------ #
    # Normalisation
    # ------------------------------------------------------------------ #
    @staticmethod
    def _first(raw: Dict[str, Any], *keys: str) -> Optional[Any]:
        """Return the first present, non-empty value among candidate keys."""
        for key in keys:
            if key in raw and raw[key] not in (None, "", []):
                return raw[key]
        return None

    def _normalise(self, raw: Dict[str, Any]) -> BookRecord:
        """Convert a raw Koha biblio payload into a normalised BookRecord."""
        biblionumber = int(
            self._first(raw, "biblio_id", "biblionumber", "id") or 0
        )
        title = str(self._first(raw, "title", "245a") or "Untitled")
        subtitle = self._first(raw, "subtitle", "medium")
        author = self._first(raw, "author", "100a", "main_author")
        pub_year = self._first(
            raw, "copyright_date", "publication_year", "publicationyear", "date"
        )
        publisher = self._first(raw, "publisher", "publisher_name", "260b")
        isbn = self._first(raw, "isbn", "020a")
        material_type = self._first(raw, "item_type", "itemtype", "material_type")
        edition = self._first(raw, "edition_statement", "edition")
        language = self._first(raw, "language", "subfield_008_35_37")

        # Subjects can arrive as a list, a delimited string, or nested objects.
        subjects_raw = self._first(raw, "subjects", "subject_headings", "650a") or []
        subjects: List[str] = []
        if isinstance(subjects_raw, str):
            subjects = [s.strip() for s in subjects_raw.split("--") if s.strip()]
        elif isinstance(subjects_raw, list):
            for s in subjects_raw:
                if isinstance(s, dict):
                    val = s.get("heading") or s.get("subject") or s.get("value")
                    if val:
                        subjects.append(str(val))
                elif s:
                    subjects.append(str(s))

        availability = self._normalise_availability(raw)

        opac_url = (
            f"{self.settings.koha_opac_url}/cgi-bin/koha/opac-detail.pl"
            f"?biblionumber={biblionumber}"
        )
        # Cover image: prefer a Koha-hosted cover, else build a fallback via ISBN.
        cover = self._first(raw, "cover_image_url", "cover_url")
        if not cover and isbn:
            cover = (
                f"{self.settings.koha_opac_url}/cgi-bin/koha/opac-image.pl"
                f"?biblionumber={biblionumber}"
            )

        return BookRecord(
            biblionumber=biblionumber,
            title=title,
            subtitle=str(subtitle) if subtitle else None,
            author=str(author) if author else None,
            publication_year=str(pub_year) if pub_year else None,
            publisher=str(publisher) if publisher else None,
            isbn=str(isbn) if isbn else None,
            subjects=subjects,
            language=str(language) if language else None,
            material_type=str(material_type) if material_type else None,
            edition=str(edition) if edition else None,
            cover_image=cover,
            opac_url=opac_url,
            availability=availability,
        )

    def _normalise_availability(self, raw: Dict[str, Any]) -> Availability:
        """Aggregate item-level availability from the embedded items array."""
        items = raw.get("items") or raw.get("_embedded", {}).get("items") or []
        if not isinstance(items, list):
            items = []
        total = len(items)
        available = 0
        branches: List[str] = []
        call_number: Optional[str] = None
        for item in items:
            if not isinstance(item, dict):
                continue
            branch = item.get("home_library_id") or item.get("holdingbranch")
            if branch and branch not in branches:
                branches.append(str(branch))
            call_number = call_number or item.get("callnumber") or item.get("call_number")
            not_available = (
                item.get("checked_out_date")
                or item.get("lost_status")
                or item.get("withdrawn")
                or item.get("not_for_loan_status")
            )
            if not not_available:
                available += 1
        return Availability(
            total_items=total,
            available_items=available,
            call_number=call_number,
            branches=branches,
            is_available=available > 0,
        )
