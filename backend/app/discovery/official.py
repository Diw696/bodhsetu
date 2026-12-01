"""Which hosts count as official, and a fetcher that cannot be turned on the server.

Official means: https, and a host under ``.gov.in`` / ``.nic.in`` or one of a
few listed regulators whose own domain is not under those (RBI, NABARD). The
host decides whether a URL is *eligible*; only fetching the document decides
whether it is *verified*.

SSRF protection, all enforced per hop (redirects are followed by hand):

* https only, default port only, no credentials in the URL;
* the host must pass :func:`is_official_host`;
* every address the host resolves to must be globally routable -- no
  loopback, private, link-local, multicast or reserved ranges;
* at most 3 redirects, a size cap enforced while streaming, a timeout.

TLS certificate checking stays on. A government server with a broken chain is
reported as unreachable, never fetched insecurely.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse

import httpx

__all__ = ["OFFICIAL_SUFFIXES", "OFFICIAL_HOSTS", "DOMAIN_AUTHORITY", "is_official_host", "is_official_url",
           "domain_authority", "FetchRefused", "safe_fetch", "MAX_BYTES"]

OFFICIAL_SUFFIXES = (".gov.in", ".nic.in")
#: Government bodies whose own domain is not under .gov.in / .nic.in.
OFFICIAL_HOSTS = frozenset({"rbi.org.in", "www.rbi.org.in", "m.rbi.org.in", "nabard.org", "www.nabard.org"})

#: Who owns a domain -- a fact about the domain, used only when the document
#: itself does not name its issuer, and labelled as such.
DOMAIN_AUTHORITY: Dict[str, str] = {
    "rbi.org.in": "Reserve Bank of India",
    "nabard.org": "National Bank for Agriculture and Rural Development (NABARD)",
    "pib.gov.in": "Press Information Bureau, Government of India",
    "pmkisan.gov.in": "Ministry of Agriculture & Farmers' Welfare (PM-KISAN)",
    "agriwelfare.gov.in": "Department of Agriculture & Farmers' Welfare",
    "pmfby.gov.in": "Department of Agriculture & Farmers' Welfare (PMFBY)",
    "egazette.gov.in": "The Gazette of India",
    "egazette.nic.in": "The Gazette of India",
    "ugc.gov.in": "University Grants Commission",
    "education.gov.in": "Ministry of Education",
    "msme.gov.in": "Ministry of Micro, Small & Medium Enterprises",
    "sebi.gov.in": "Securities and Exchange Board of India",
    "irdai.gov.in": "Insurance Regulatory and Development Authority of India",
    "incometaxindia.gov.in": "Income Tax Department",
    "cbic.gov.in": "Central Board of Indirect Taxes and Customs",
    "india.gov.in": "National Portal of India",
    "data.gov.in": "Open Government Data Platform India",
    "scholarships.gov.in": "National Scholarship Portal",
    "pmjdy.gov.in": "Department of Financial Services (PMJDY)",
    "rural.gov.in": "Ministry of Rural Development",
    "labour.gov.in": "Ministry of Labour & Employment",
    "rajasthan.gov.in": "Government of Rajasthan",
}

MAX_BYTES = 15 * 1024 * 1024
TIMEOUT_SECONDS = 25.0
MAX_REDIRECTS = 3
USER_AGENT = "BodhSetu-PolicyDiscovery/1.0 (policy research; respects robots and rate limits)"


class FetchRefused(RuntimeError):
    """A URL was refused or could not be read. The message is safe to show."""


def is_official_host(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    return bool(host) and (host in OFFICIAL_HOSTS or host.endswith(OFFICIAL_SUFFIXES))


def is_official_url(url: str) -> bool:
    try:
        p = urlparse(url)
    except ValueError:
        return False
    return (p.scheme == "https" and not p.username and not p.password and p.port in (None, 443)
            and is_official_host(p.hostname or ""))


def domain_authority(host: str) -> Optional[str]:
    """The owner of a domain we know, matching the host or any parent domain."""
    host = (host or "").lower()
    parts = host.split(".")
    for i in range(len(parts) - 1):
        hit = DOMAIN_AUTHORITY.get(".".join(parts[i:]))
        if hit:
            return hit
    return None


def _public_addresses_only(host: str) -> None:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise FetchRefused("the site's address could not be found") from None
    if not infos:
        raise FetchRefused("the site's address could not be found")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise FetchRefused("the address points inside a private network, so it was not contacted")


def safe_fetch(url: str, *, client: Optional[httpx.Client] = None,
               resolve=_public_addresses_only) -> Tuple[str, bytes, str]:
    """Fetch an official URL. Returns (final_url, body, content_type)."""
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False,
                                    headers={"User-Agent": USER_AGENT})
    try:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if not is_official_url(current):
                raise FetchRefused("only https addresses on official government sites are fetched")
            resolve(urlparse(current).hostname or "")
            try:
                with client.stream("GET", current) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            raise FetchRefused("the site sent a redirect without a destination")
                        current = urljoin(current, location)
                        continue
                    if response.status_code != 200:
                        raise FetchRefused(f"the site answered HTTP {response.status_code}")
                    declared = int(response.headers.get("content-length") or 0)
                    if declared > MAX_BYTES:
                        raise FetchRefused("the document is larger than the 15 MB limit")
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            raise FetchRefused("the document is larger than the 15 MB limit")
                    ctype = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
                    return current, bytes(body), ctype
            except httpx.TimeoutException:
                raise FetchRefused("the site did not answer in time") from None
            except httpx.HTTPError as exc:
                name = type(exc).__name__
                if "SSL" in str(exc) or "certificate" in str(exc).lower():
                    raise FetchRefused("the site's security certificate could not be verified, "
                                       "so it was not read") from None
                raise FetchRefused(f"the site could not be reached ({name})") from None
        raise FetchRefused("too many redirects")
    finally:
        if own:
            client.close()
