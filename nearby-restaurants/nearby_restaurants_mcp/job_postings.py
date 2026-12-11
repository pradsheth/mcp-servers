"""Find recent job postings on a business's own website.

Most hiring sites (careers pages, applicant tracking systems such as Workday, iCIMS or
SmartRecruiters, and Google for Jobs-ready pages) publish each opening as schema.org
JobPosting structured data (JSON-LD), which includes the title, location and the date it
was posted. This module reads that data:

  1. Fetch the business's website and look for JobPosting data on it.
  2. Follow links that look like a careers or jobs page (up to 3), and read those.
  3. If a careers page lists openings without the data, follow links that look like
     individual openings (up to the page budget) and read those.

It keeps only postings dated within the last `max_age_days` (undated postings are left
out, because their age can't be shown), that haven't expired, and that are near the
business when the posting says where it is.

Politeness and safety:
  * robots.txt is honored for every page (a site whose robots.txt can't be read because
    of a server error is skipped, as the robots.txt standard says).
  * Only public http(s) addresses are fetched: private, loopback and link-local
    addresses are refused, including after redirects. Websites come from map data
    that anyone can edit, so this matters.
  * Pages are size-capped, and the whole lookup has a time budget.

Limits: openings that a site only renders with JavaScript (no JSON-LD in the HTML) are
not found. Results say how many pages were read, so the caller can show that.
"""

from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from . import restaurants as r

MAX_PAGE_BYTES = 2_000_000
DEFAULT_MAX_AGE_DAYS = 3
DEFAULT_MAX_PAGES = 12
DEFAULT_TIME_BUDGET = 15.0
PER_REQUEST_TIMEOUT = 8.0
MAX_CAREERS_LINKS = 3

CAREERS_WORDS = ("careers", "career", "jobs", "job-openings", "employment", "join-our-team", "join-the-team",
                 "join-us", "work-with-us", "work-for-us", "now-hiring", "hiring", "opportunities")
CAREERS_TEXT = re.compile(r"\b(careers?|jobs?|employment|join (our|the) (team|crew)|work (with|for) us|now hiring|we'?re hiring)\b", re.I)
JOB_LINK = re.compile(r"/(job|jobs|position|positions|opening|openings|posting|postings|requisition|vacanc\w*)/[^/?#]+", re.I)


class Page:
    """A fetched page: the final URL after redirects, its status and its text."""

    def __init__(self, url: str, status: int, text: str):
        self.url, self.status, self.text = url, status, text


# A page fetcher takes (url, timeout_seconds) and returns a Page, or raises r.FetchError.
PageFetcher = Callable[[str, float], Page]


# ---------------------------------------------------------------- fetching


def is_public_url(url: str, resolve: Callable[[str], list[str]] | None = None) -> bool:
    """True if url is http(s) and its host resolves only to public internet addresses."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    host = parts.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        addresses = [str(ipaddress.ip_address(host))]  # An IP address written in the URL.
    except ValueError:
        try:
            addresses = (resolve or _resolve)(host)
        except OSError:
            # Behind an HTTP(S) proxy the proxy resolves names, and this machine may not be able to.
            return _uses_proxy(url)
    if not addresses:
        return False
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if not ip.is_global or ip.is_multicast:
            return False
    return True


def _uses_proxy(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    return bool(urllib.request.getproxies().get(parts.scheme)) and not urllib.request.proxy_bypass(parts.hostname or "")


def _resolve(host: str) -> list[str]:
    return list({info[4][0] for info in socket.getaddrinfo(host, None)})


class _PublicOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_public_url(newurl):
            raise r.FetchError(f"{urllib.parse.urlsplit(newurl).netloc}: redirect to a non-public address refused", retryable=False)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_page(url: str, timeout: float = PER_REQUEST_TIMEOUT) -> Page:
    """Fetch a public web page as text (at most MAX_PAGE_BYTES)."""
    host = urllib.parse.urlsplit(url).netloc
    if not is_public_url(url):
        raise r.FetchError(f"{host}: not a public web address", retryable=False)
    opener = urllib.request.build_opener(
        _PublicOnlyRedirects, urllib.request.HTTPSHandler(context=r._get_ssl_context()))
    req = urllib.request.Request(url, headers={
        "User-Agent": r.USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(MAX_PAGE_BYTES)
            charset = resp.headers.get_content_charset() or "utf-8"
            return Page(resp.geturl(), resp.status, body.decode(charset, "replace"))
    except urllib.error.HTTPError as e:
        return Page(url, e.code, "")
    except urllib.error.URLError as e:
        if isinstance(e.reason, TimeoutError):
            raise r.FetchError(f"{host}: no answer within {timeout:g} seconds", retryable=False) from e
        raise r.FetchError(f"{host}: could not connect ({e.reason})") from e
    except (TimeoutError, OSError) as e:
        raise r.FetchError(f"{host}: {type(e).__name__} ({e})", retryable=False) from e


# ---------------------------------------------------------------- parsing


_LD_JSON = re.compile(r"<script\b[^>]*type\s*=\s*[\"']?application/ld\+json[\"']?[^>]*>(.*?)</script>", re.I | re.S)
_ANCHOR = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.I | re.S)
_HREF = re.compile(r"\bhref\s*=\s*(\"([^\"]*)\"|'([^']*)'|([^\s>]+))", re.I)


def _types(node: dict[str, Any]) -> list[str]:
    t = node.get("@type")
    return [str(x) for x in t] if isinstance(t, list) else [str(t)] if t else []


def json_ld_job_postings(page_html: str) -> list[dict[str, Any]]:
    """Every schema.org JobPosting object in a page's JSON-LD blocks."""
    found: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            if any(t.split("/")[-1] == "JobPosting" for t in _types(node)):
                found.append(node)
                return
            for key in ("@graph", "itemListElement", "item", "mainEntity", "hasPart"):
                if key in node:
                    walk(node[key])

    for block in _LD_JSON.findall(page_html):
        text = html.unescape(block.strip()) if block.strip().startswith("&") else block.strip()
        text = re.sub(r"^\s*<!--|-->\s*$", "", text)
        try:
            walk(json.loads(text, strict=False))
        except ValueError:
            continue
    return found


def page_links(page_html: str, base_url: str) -> list[tuple[str, str]]:
    """(absolute URL, link text) for each http(s) link on a page, in order, without duplicates."""
    seen: set[str] = set()
    links = []
    for attrs, inner in _ANCHOR.findall(page_html):
        m = _HREF.search(attrs)
        if not m:
            continue
        href = html.unescape(next(g for g in m.groups()[1:] if g is not None)).strip()
        url = urllib.parse.urldefrag(urllib.parse.urljoin(base_url, href))[0]
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", inner)).split())
        links.append((url, text))
    return links


def careers_links(page_html: str, base_url: str, limit: int = MAX_CAREERS_LINKS) -> list[str]:
    """Links that look like a careers or jobs page, best first."""
    scored = []
    for index, (url, text) in enumerate(page_links(page_html, base_url)):
        parts = urllib.parse.urlsplit(url)
        path = parts.path.lower()
        host = parts.netloc.lower()
        score = 0
        if any(re.search(rf"(^|[/_.-]){re.escape(w)}([/_.-]|$)", path) for w in CAREERS_WORDS):
            score += 2
        if host.startswith(("careers.", "jobs.", "career.")):
            score += 2
        if CAREERS_TEXT.search(text):
            score += 2
        if score:
            scored.append((-score, index, url))
    return [url for _, _, url in sorted(scored)[:limit]]


def job_detail_links(page_html: str, base_url: str, limit: int) -> list[str]:
    """Links on a careers page that look like individual openings."""
    return [url for url, _ in page_links(page_html, base_url) if JOB_LINK.search(urllib.parse.urlsplit(url).path)][:limit]


def _text(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("name") or value.get("@value")
    if isinstance(value, list):
        value = ", ".join(t for t in (_text(v) for v in value) if t)
    if value is None:
        return None
    cleaned = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", str(value))).split())
    return cleaned or None


def parse_date(value: Any) -> date | None:
    """A date from a schema.org date or date-time string."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    return None


def _locations(posting: dict[str, Any]) -> list[dict[str, Any]]:
    raw = posting.get("jobLocation")
    places = raw if isinstance(raw, list) else [raw] if raw else []
    out = []
    for place in places:
        if not isinstance(place, dict):
            continue
        address = place.get("address") if isinstance(place.get("address"), dict) else {}
        geo = place.get("geo") if isinstance(place.get("geo"), dict) else {}
        loc = {
            "street": _text(address.get("streetAddress")),
            "city": _text(address.get("addressLocality")),
            "region": _text(address.get("addressRegion")),
            "postcode": _text(address.get("postalCode")),
            "latitude": None,
            "longitude": None,
        }
        try:
            loc["latitude"], loc["longitude"] = float(geo["latitude"]), float(geo["longitude"])
        except (KeyError, TypeError, ValueError):
            pass
        if any(v is not None for v in loc.values()):
            out.append(loc)
    return out


def _salary(posting: dict[str, Any]) -> str | None:
    pay = posting.get("baseSalary")
    if not isinstance(pay, dict):
        return _text(pay)
    value = pay.get("value")
    currency = pay.get("currency") or ""
    unit = ""
    if isinstance(value, dict):
        unit = str(value.get("unitText") or "").lower()
        low, high, exact = value.get("minValue"), value.get("maxValue"), value.get("value")
        amount = f"{low}-{high}" if low and high and low != high else str(exact or low or high or "")
    else:
        amount = str(value or "")
    if not amount:
        return None
    symbol = "$" if currency in ("USD", "") else f"{currency} "
    return f"{symbol}{amount}" + (f" per {unit}" if unit else "")


def normalize_posting(posting: dict[str, Any], page_url: str) -> dict[str, Any]:
    org = posting.get("hiringOrganization")
    employment = posting.get("employmentType")
    url = posting.get("url") or posting.get("sameAs")
    url = url if isinstance(url, str) and url.startswith(("http://", "https://")) else page_url
    locations = _locations(posting)
    posted, expires = parse_date(posting.get("datePosted")), parse_date(posting.get("validThrough"))
    return {
        "title": _text(posting.get("title")) or _text(posting.get("name")) or "Job opening",
        "employer": _text(org),
        "date_posted": posted.isoformat() if posted else None,
        "valid_through": expires.isoformat() if expires else None,
        "employment_type": _text(employment),
        "pay": _salary(posting),
        "locations": locations,
        "url": url,
        "source_page": page_url,
    }


# ---------------------------------------------------------------- filtering


def _near(posting: dict[str, Any], latitude: float | None, longitude: float | None, radius_miles: float,
          city: str | None, postcode: str | None) -> bool | None:
    """True/False if the posting's location is/isn't near; None if it doesn't say where it is."""
    locations = posting["locations"]
    if not locations:
        return None
    for loc in locations:
        if latitude is not None and longitude is not None and loc["latitude"] is not None:
            miles = r.haversine_m(latitude, longitude, loc["latitude"], loc["longitude"]) / r.METERS_PER_MILE
            if miles <= radius_miles:
                return True
            continue
        if postcode and loc["postcode"] and loc["postcode"].strip()[:5] == postcode.strip()[:5]:
            return True
        if city and loc["city"] and loc["city"].strip().lower() == city.strip().lower():
            return True
        if not (city or postcode) and (latitude is None or loc["latitude"] is None):
            return None  # Nothing to compare against.
    return False


# ---------------------------------------------------------------- robots.txt


@dataclass
class _Robots:
    fetch: PageFetcher
    parsers: dict[str, urllib.robotparser.RobotFileParser | None] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)

    def failure(self, url: str) -> str | None:
        parts = urllib.parse.urlsplit(url)
        return self.failures.get(f"{parts.scheme}://{parts.netloc}")

    def allowed(self, url: str, timeout: float) -> bool:
        parts = urllib.parse.urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.parsers:
            parser = urllib.robotparser.RobotFileParser()
            try:
                page = self.fetch(f"{origin}/robots.txt", timeout)
                if page.status >= 500:
                    parser = None  # Can't tell what's allowed: don't crawl.
                    self.failures[origin] = f"{parts.netloc}: robots.txt returned HTTP {page.status}, so the site was skipped"
                elif page.status >= 400:
                    parser.parse([])  # No robots.txt: everything is allowed.
                else:
                    parser.parse(page.text.splitlines())
            except r.FetchError as e:
                parser = None
                self.failures[origin] = f"{e} (while reading robots.txt, so the site was skipped)"
            self.parsers[origin] = parser
        parser = self.parsers[origin]
        return bool(parser and parser.can_fetch(r.USER_AGENT, url))


# ---------------------------------------------------------------- main entry


def find_job_postings(
    website: str,
    business_name: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    radius_miles: float = 10.0,
    city: str | None = None,
    postcode: str | None = None,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    max_pages: int = DEFAULT_MAX_PAGES,
    time_budget_seconds: float = DEFAULT_TIME_BUDGET,
    fetch: PageFetcher | None = None,
    today: date | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Recent job postings on a business's website. Never raises for a site problem; see `errors`."""
    website = (website or "").strip()
    if website and "://" not in website:
        website = "https://" + website
    if not website.startswith(("http://", "https://")):
        raise r.LookupError_("website must be an http(s) address, e.g. https://www.example.com")
    fetch = fetch or fetch_page
    today = today or datetime.now(timezone.utc).date()
    max_age_days = max(0, min(int(max_age_days), 30))
    max_pages = max(1, min(int(max_pages), 25))
    deadline = clock() + max(1.0, min(float(time_budget_seconds), 60.0))
    oldest = today - timedelta(days=max_age_days)

    robots = _Robots(fetch)
    visited: list[str] = []
    careers_pages: list[str] = []
    blocked: list[str] = []
    errors: list[str] = []
    raw: list[dict[str, Any]] = []
    out_of_time = False

    def read(url: str) -> Page | None:
        nonlocal out_of_time
        if url in visited or len(visited) >= max_pages:
            return None
        remaining = deadline - clock()
        if remaining <= 0.5:
            out_of_time = True
            return None
        timeout = min(PER_REQUEST_TIMEOUT, remaining)
        try:
            if not robots.allowed(url, timeout):
                failure = robots.failure(url)
                if failure:
                    if failure not in errors:
                        errors.append(failure)
                else:
                    blocked.append(url)
                return None
            visited.append(url)
            page = fetch(url, min(PER_REQUEST_TIMEOUT, max(0.5, deadline - clock())))
        except r.FetchError as e:
            errors.append(str(e))
            return None
        if page.status >= 400:
            errors.append(f"{urllib.parse.urlsplit(url).netloc} returned HTTP {page.status} for {url}")
            return None
        for posting in json_ld_job_postings(page.text):
            raw.append(normalize_posting(posting, page.url))
        return page

    home = read(website)
    if home is not None:
        for careers_url in careers_links(home.text, home.url):
            before = len(raw)
            page = read(careers_url)
            if page is None:
                continue
            careers_pages.append(page.url)
            if len(raw) == before:
                # A listing page without structured data: read the openings it links to.
                for job_url in job_detail_links(page.text, page.url, max_pages):
                    if read(job_url) is None and (out_of_time or len(visited) >= max_pages):
                        break

    skipped = {"older": 0, "undated": 0, "expired": 0, "elsewhere": 0}
    seen: set[tuple[str, str, str]] = set()
    postings = []
    for posting in raw:
        key = (posting["title"].lower(), posting["url"], posting["date_posted"] or "")
        if key in seen:
            continue
        seen.add(key)
        posted = parse_date(posting["date_posted"])
        if posted is None:
            skipped["undated"] += 1
            continue
        if posted < oldest:
            skipped["older"] += 1
            continue
        expires = parse_date(posting["valid_through"])
        if expires is not None and expires < today:
            skipped["expired"] += 1
            continue
        near = _near(posting, latitude, longitude, radius_miles, city, postcode)
        if near is False:
            skipped["elsewhere"] += 1
            continue
        posting["location_known"] = near is True
        posting["employer"] = posting["employer"] or business_name
        posting["age_days"] = (today - posted).days
        postings.append(posting)
    postings.sort(key=lambda p: p["date_posted"], reverse=True)

    return {
        "website": website,
        "business_name": business_name,
        "checked_on": today.isoformat(),
        "max_age_days": max_age_days,
        "postings": postings,
        "careers_pages": careers_pages,
        "pages_read": visited,
        "blocked_by_robots_txt": blocked,
        "skipped": skipped,
        "out_of_time": out_of_time,
        "errors": errors[:5],
    }
