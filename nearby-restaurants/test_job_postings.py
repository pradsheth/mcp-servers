"""Offline tests for find_job_postings: web pages are replaced by canned HTML."""

import json
import unittest
import unittest.mock
from datetime import date

from nearby_restaurants_mcp import job_postings as jp
from nearby_restaurants_mcp import restaurants as r

TODAY = date(2026, 12, 10)


def ld(*postings):
    return f'<script type="application/ld+json">{json.dumps(list(postings) if len(postings) > 1 else postings[0])}</script>'


def posting(title, posted, city="Austin", postcode="78701", lat=None, lon=None, **extra):
    place = {"@type": "Place", "address": {"@type": "PostalAddress", "addressLocality": city, "addressRegion": "TX", "postalCode": postcode}}
    if lat is not None:
        place["geo"] = {"@type": "GeoCoordinates", "latitude": lat, "longitude": lon}
    return {"@context": "https://schema.org", "@type": "JobPosting", "title": title, "datePosted": posted,
            "hiringOrganization": {"@type": "Organization", "name": "Joe's Tacos"}, "jobLocation": place, **extra}


class FakeSite:
    def __init__(self, pages, robots="User-agent: *\nAllow: /"):
        self.pages = {"https://joes.example/robots.txt": robots, **pages}
        self.calls = []

    def __call__(self, url, timeout):
        self.calls.append(url)
        if url not in self.pages:
            return jp.Page(url, 404, "")
        body = self.pages[url]
        if isinstance(body, Exception):
            raise body
        return jp.Page(url, 200, body)


def run(site, **kwargs):
    return jp.find_job_postings("https://joes.example/", fetch=site, today=TODAY, **kwargs)


class FindJobPostingsTest(unittest.TestCase):
    def test_reads_postings_on_careers_page_and_keeps_last_three_days(self):
        site = FakeSite({
            "https://joes.example/": '<a href="/menu">Menu</a> <a href="/careers">Join our team</a>',
            "https://joes.example/careers": ld(
                posting("Line cook", "2026-12-09T08:00:00Z", baseSalary={"currency": "USD", "value": {"minValue": 15, "maxValue": 18, "unitText": "HOUR"}}),
                posting("Cashier", "2026-12-07"),
                posting("Manager", "2026-11-01"),
                {"@type": "JobPosting", "title": "Host"},
                posting("Server", "2026-12-08", validThrough="2026-12-09"),
            ),
        })
        out = run(site)
        self.assertEqual([p["title"] for p in out["postings"]], ["Line cook", "Cashier"])
        cook = out["postings"][0]
        self.assertEqual(cook["date_posted"], "2026-12-09")
        self.assertEqual(cook["age_days"], 1)
        self.assertEqual(cook["pay"], "$15-18 per hour")
        self.assertEqual(cook["employer"], "Joe's Tacos")
        self.assertEqual(cook["url"], "https://joes.example/careers")
        self.assertEqual(out["careers_pages"], ["https://joes.example/careers"])
        self.assertEqual(out["skipped"], {"older": 1, "undated": 1, "expired": 1, "elsewhere": 0})

    def test_max_age_days_is_adjustable(self):
        site = FakeSite({"https://joes.example/": ld(posting("Cashier", "2026-12-01"))})
        self.assertEqual(run(site)["postings"], [])
        self.assertEqual(len(run(site, max_age_days=10)["postings"]), 1)

    def test_follows_job_links_when_careers_page_has_no_data(self):
        site = FakeSite({
            "https://joes.example/": '<a href="https://jobs.joes.example/">Careers</a>',
            "https://jobs.joes.example/robots.txt": "",
            "https://jobs.joes.example/": '<a href="/job/123-cook">Cook</a><a href="/about">About</a><a href="/job/456-dish">Dish</a>',
            "https://jobs.joes.example/job/123-cook": ld(posting("Cook", "2026-12-10", url="https://jobs.joes.example/job/123-cook")),
            "https://jobs.joes.example/job/456-dish": "<p>Dishwasher</p>",
        })
        out = run(site)
        self.assertEqual([p["title"] for p in out["postings"]], ["Cook"])
        self.assertNotIn("https://jobs.joes.example/about", site.calls)

    def test_location_filter_uses_coordinates_then_city_or_zip(self):
        site = FakeSite({"https://joes.example/": ld(
            posting("Austin cook", "2026-12-09", lat=30.27, lon=-97.74),
            posting("Dallas cook", "2026-12-09", city="Dallas", postcode="75201", lat=32.78, lon=-96.80),
            posting("Round Rock cook", "2026-12-09", city="Round Rock", postcode="78664"),
            {"@type": "JobPosting", "title": "Anywhere cook", "datePosted": "2026-12-09"},
        )})
        out = run(site, latitude=30.2672, longitude=-97.7431, radius_miles=5, city="Austin", postcode="78701-1234")
        self.assertEqual(sorted(p["title"] for p in out["postings"]), ["Anywhere cook", "Austin cook"])
        self.assertEqual(out["skipped"]["elsewhere"], 2)
        anywhere = next(p for p in out["postings"] if p["title"] == "Anywhere cook")
        self.assertFalse(anywhere["location_known"])

    def test_honors_robots_txt(self):
        site = FakeSite({
            "https://joes.example/": '<a href="/careers">Careers</a>',
            "https://joes.example/careers": ld(posting("Cook", "2026-12-09")),
        }, robots="User-agent: *\nDisallow: /careers")
        out = run(site)
        self.assertEqual(out["postings"], [])
        self.assertEqual(out["blocked_by_robots_txt"], ["https://joes.example/careers"])
        self.assertNotIn("https://joes.example/careers", site.calls)

    def test_robots_server_error_means_skip_site(self):
        site = FakeSite({"https://joes.example/robots.txt": r.FetchError("down"), "https://joes.example/": ld(posting("Cook", "2026-12-09"))})
        out = run(site)
        self.assertEqual(out["postings"], [])
        self.assertEqual(out["blocked_by_robots_txt"], [])
        self.assertIn("robots.txt", out["errors"][0])

    def test_site_errors_are_reported_not_raised(self):
        site = FakeSite({"https://joes.example/": r.FetchError("joes.example: could not connect")})
        out = run(site)
        self.assertEqual(out["postings"], [])
        self.assertIn("could not connect", out["errors"][0])

    def test_time_budget_and_page_limit(self):
        ticks = iter(range(0, 1000, 10))
        site = FakeSite({"https://joes.example/": '<a href="/careers">Careers</a>', "https://joes.example/careers": ld(posting("Cook", "2026-12-09"))})
        out = jp.find_job_postings("https://joes.example/", fetch=site, today=TODAY, time_budget_seconds=15, clock=lambda: next(ticks))
        self.assertTrue(out["out_of_time"])
        many = {"https://joes.example/": '<a href="/careers">Careers</a>',
                "https://joes.example/careers": "".join(f'<a href="/jobs/{i}">Job {i}</a>' for i in range(40))}
        out = run(FakeSite(many), max_pages=5)
        self.assertEqual(len(out["pages_read"]), 5)

    def test_graph_and_item_list(self):
        html = ld({"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem", "item": posting("Barista", "2026-12-10")}]}]})
        self.assertEqual([p["title"] for p in jp.json_ld_job_postings(html)], ["Barista"])

    def test_rejects_bad_website(self):
        with self.assertRaises(r.LookupError_):
            jp.find_job_postings("ftp://joes.example", fetch=FakeSite({}))

    def test_public_url_check(self):
        resolve = {"pub.example": ["93.184.216.34"], "lan.example": ["192.168.1.5"], "local.example": ["127.0.0.1"],
                   "v6.example": ["::1"], "mixed.example": ["93.184.216.34", "10.0.0.1"]}.get
        self.assertTrue(jp.is_public_url("https://pub.example/careers", resolve=resolve))
        for host in ("lan.example", "local.example", "v6.example", "mixed.example"):
            self.assertFalse(jp.is_public_url(f"https://{host}/", resolve=resolve), host)
        self.assertFalse(jp.is_public_url("file:///etc/passwd", resolve=resolve))
        self.assertFalse(jp.is_public_url("http://127.0.0.1:8080/", resolve=resolve))
        self.assertFalse(jp.is_public_url("http://[::1]/", resolve=resolve))
        self.assertFalse(jp.is_public_url("http://localhost/", resolve=resolve))
        self.assertFalse(jp.is_public_url("http://169.254.169.254/latest/meta-data", resolve=resolve))

    def test_unresolvable_host_allowed_only_through_a_proxy(self):
        def fail(host):
            raise OSError("no DNS")
        with unittest.mock.patch.dict("os.environ", {"https_proxy": "", "HTTPS_PROXY": "", "no_proxy": "", "NO_PROXY": ""}):
            self.assertFalse(jp.is_public_url("https://pub.example/", resolve=fail))
        with unittest.mock.patch.dict("os.environ", {"https_proxy": "http://proxy.corp:3128", "HTTPS_PROXY": "http://proxy.corp:3128", "no_proxy": "", "NO_PROXY": ""}):
            self.assertTrue(jp.is_public_url("https://pub.example/", resolve=fail))

    def test_careers_link_ranking(self):
        page = '<a href="/menu">Menu</a><a href="/about-us">About</a><a href="/careers">Careers</a><a href="https://careers.chain.example/">Work here</a><a href="/blog/we-are-hiring">News</a>'
        self.assertEqual(jp.careers_links(page, "https://joes.example/"),
                         ["https://joes.example/careers", "https://careers.chain.example/", "https://joes.example/blog/we-are-hiring"])


if __name__ == "__main__":
    unittest.main()
