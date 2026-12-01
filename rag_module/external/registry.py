"""Which outside sources BodhSetu may read, and how far each is trusted.

Two tiers, kept apart on purpose:

* ``official`` -- a document published by the issuing government body, on its
  own domain. Each entry below was fetched and read before it was listed.
  This is the only tier whose text may be used to say what a scheme requires.
* ``background`` -- Wikipedia. Useful for "what is this scheme", never for
  "do I qualify". The prompt tells the model so, and the UI labels it.

The registry is a short, curated list rather than a crawler: a scheme's rules
change, a stale or wrong page quoted as official is worse than no page, and a
list a person has read can be reviewed in a pull request. Add an entry only
after opening the document. ``as_of`` is the date the *document itself* states
(or the best the publisher gives), shown to the reader next to every answer.
``summary`` is one plain sentence a person wrote after reading the
document; it is shown on suggestion cards and is never fed to the model.
``audiences`` are the occupation keys the scheme is for (see
``personalization.occupation_key``); a source is offered to someone outside
them only when they name its topic themselves.

Most non-farm entries are Press Information Bureau "backgrounders": official,
dated, plain-language summaries from the Government of India. They were chosen
where a ministry's own guideline PDF was unreachable from here (404, broken
certificate chain, or a JavaScript-only portal); they are official, but they are
summaries, and an answer built on one says so via its title and date.

myScheme (myscheme.gov.in) is deliberately absent: its search API answers
401 without an API key and its scheme pages are rendered in the browser, so
there is nothing legitimate to fetch. A key from the portal's owners would
make it a third tier here.

pmkisan.gov.in itself is not used: that server omits its intermediate TLS
certificate, which browsers and Windows curl repair silently and Python does
not. Certificate checking stays on; the same guidelines are served, valid, from
fw.pmkisan.gov.in.
"""

from __future__ import annotations

from typing import Dict, List
from urllib.parse import urlparse

__all__ = [
    "ALLOWED_HOSTS",
    "OFFICIAL_SOURCES",
    "WIKIPEDIA_HOST",
    "WIKIPEDIA_TOPICS",
    "is_allowed_url",
]

WIKIPEDIA_HOST = "en.wikipedia.org"

#: Exact hostnames the fetcher will contact (after any redirect, too).
ALLOWED_HOSTS = frozenset(
    {
        WIKIPEDIA_HOST,
        "fw.pmkisan.gov.in",
        "pmfby.gov.in",
        "www.rbi.org.in",
        "rbi.org.in",
        "static.pib.gov.in",
        "www.pib.gov.in",
        "scholarships.gov.in",
        "csc.gov.in",
        "pmjdy.gov.in",
    }
)

_PIB = "Press Information Bureau, Government of India"

OFFICIAL_SOURCES: List[Dict[str, object]] = [
    # ------------------------------------------------------------- farmers
    {
        "id": "pm-kisan-guidelines",
        "short": "PM-KISAN",
        "title": "PM-KISAN Scheme Operational Guidelines",
        "publisher": "Ministry of Agriculture & Farmers' Welfare, Government of India",
        "url": "https://fw.pmkisan.gov.in/Documents/Revised%20Operational%20Guidelines%20-%20PM-Kisan%20Scheme.pdf",
        # The file this address served on 18 November 2026 is headed 21.6.2019.
        # On 30 November 2026 the address answered HTTP 404.
        "as_of": "revised as on 21.6.2019",
        "summary": "Income support for land-holding farmer families, paid in instalments directly into their bank accounts.",
        "audiences": ["farmer"],
        "tags": "pm-kisan kisan samman nidhi farmer farmers income support cash transfer "
                "land holding landholding eligibility exclusion beneficiary agriculture",
    },
    {
        "id": "pmfby-guidelines",
        "short": "PMFBY crop insurance",
        "title": "Pradhan Mantri Fasal Bima Yojana (PMFBY) Operational Guidelines (Revamped)",
        "publisher": "Department of Agriculture, Cooperation & Farmers Welfare, Government of India",
        "url": "https://pmfby.gov.in/pdf/Revamped%20OGs_Final.pdf",
        "as_of": "revamped guidelines effective Kharif 2020",
        "summary": "Crop insurance for farmers: what is covered, premiums, and how claims are settled.",
        "audiences": ["farmer"],
        "tags": "fasal bima crop insurance pmfby premium claim farmer farmers crop loss "
                "agriculture kharif rabi insurance cover",
    },
    {
        "id": "rbi-kcc-master-circular",
        "short": "the Kisan Credit Card",
        "title": "Master Circular - Kisan Credit Card (KCC) Scheme",
        "publisher": "Reserve Bank of India",
        "url": "https://www.rbi.org.in/commonman/Upload/English/Notification/PDFs/04MCKCC03072017.pdf",
        "as_of": "3 July 2017 (consolidates guidelines up to 30 June 2017; later circulars may supersede)",
        "summary": "RBI's rules for the Kisan Credit Card: short-term crop loans and credit from banks.",
        "audiences": ["farmer"],
        "tags": "kisan credit card kcc farmer farmers crop loan credit interest subvention "
                "agriculture short term loan bank",
    },
    {
        "id": "pib-kcc-backgrounder",
        "short": "the Kisan Credit Card",
        "title": "Kisan Credit Card: Fueling Growth in Agriculture (PIB backgrounder)",
        "publisher": _PIB,
        "url": "https://static.pib.gov.in/WriteReadData/specificdocs/documents/2026/mar/doc2026311819801.pdf",
        "as_of": "March 2026",
        "summary": "Government overview of the Kisan Credit Card and its interest subvention.",
        "audiences": ["farmer"],
        "tags": "kisan credit card kcc farmer farmers loan credit interest subvention "
                "agriculture collateral limit",
    },
    # ------------------------------------------------------------ students
    {
        "id": "pm-usp-csss-guidelines",
        "short": "the PM-USP scholarship",
        "title": "PM-USP Central Sector Scheme of Scholarship for College and University Students: Guidelines",
        "publisher": "Ministry of Education, Government of India (National Scholarship Portal)",
        "url": "https://scholarships.gov.in/public/schemeGuidelines/CSSS_GUIDLINES_06022024.pdf",
        "as_of": "6 February 2024 (applicable from academic year 2022-23)",
        "summary": "Scholarships for meritorious students from poor families, awarded on Class XII results, "
                   "for graduate, postgraduate and professional courses.",
        "audiences": ["student"],
        "tags": "scholarship scholarships student students college university education "
                "merit class xii higher studies pm-usp csss nsp national portal",
    },
    {
        "id": "pib-pm-internship",
        "short": "the PM Internship Scheme",
        "title": "Prime Minister's Internship Scheme (PIB backgrounder)",
        "publisher": _PIB + " (Ministry of Corporate Affairs)",
        "url": "https://static.pib.gov.in/WriteReadData/specificdocs/documents/2024/oct/doc20241012415201.pdf",
        "as_of": "12 October 2024",
        "summary": "Internships with leading companies for young people, launched 3 October 2024, "
                   "across 24 sectors, applied for through an online portal.",
        "audiences": ["student", "job_seeker"],
        "tags": "internship internships intern pm internship scheme youth young job jobs "
                "skills company companies stipend employment career",
    },
    # --------------------------------------------------- self-employed / work
    {
        "id": "pib-mudra",
        "short": "a MUDRA loan",
        "title": "11 Years of Pradhan Mantri MUDRA Yojana (PIB backgrounder)",
        "publisher": _PIB,
        "url": "https://static.pib.gov.in/WriteReadData/specificdocs/documents/2026/apr/doc202648842601.pdf",
        "as_of": "8 April 2026",
        "summary": "Collateral-free bank loans for small and micro businesses: shops, services, "
                   "small manufacturing and transport.",
        "audiences": ["self_employed", "job_seeker", "homemaker"],
        "tags": "mudra pmmy loan loans business enterprise entrepreneur micro small shop "
                "self-employed self-employment shishu kishore tarun credit start",
    },
    # ---------------------------------------- unorganised / daily-wage workers
    {
        "id": "pib-pm-sym",
        "short": "the PM-SYM pension",
        "title": "Pradhan Mantri Shram Yogi Maandhan (PM-SYM) (PIB backgrounder)",
        "publisher": _PIB + " (Ministry of Labour and Employment)",
        "url": "https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/mar/doc202534512301.pdf",
        "as_of": "4 March 2025",
        "summary": "A voluntary pension scheme for unorganised workers earning up to ₹15,000 a month: "
                   "a minimum pension of ₹3,000 a month after age 60.",
        "audiences": ["daily_wage", "homemaker"],
        "tags": "pm-sym shram yogi maandhan pension unorganised unorganized worker workers "
                "labour labourer daily wage informal old age monthly",
    },
    {
        "id": "csc-pm-sym-faq",
        "short": "the PM-SYM pension",
        "title": "PM-SYM: Frequently Asked Questions",
        "publisher": "CSC e-Governance Services India (Ministry of Electronics & IT)",
        "url": "https://csc.gov.in/notification/FAQ%20PMSYM.PDF",
        "as_of": "date not stated in the document",
        "summary": "Questions and answers on joining PM-SYM through a Common Service Centre.",
        "audiences": ["daily_wage"],
        "tags": "pm-sym shram yogi maandhan pension faq enrol enrolment unorganised worker "
                "csc common service centre daily wage",
    },
    {
        "id": "pib-apy",
        "short": "Atal Pension Yojana",
        "title": "Atal Pension Yojana (APY) (PIB backgrounder)",
        "publisher": _PIB,
        "url": "https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/may/doc202558551701.pdf",
        "as_of": "8 May 2025",
        "summary": "A voluntary retirement-savings scheme with a defined pension, aimed mainly at "
                   "workers in the informal sector.",
        "audiences": ["daily_wage", "salaried", "homemaker", "general"],
        "tags": "atal pension yojana apy pension retirement savings old age unorganised "
                "informal worker contribution",
    },
    # ----------------------------------------------------------- homemakers
    {
        "id": "pib-day-nrlm",
        "short": "a self-help group under DAY-NRLM",
        "title": "Deendayal Antyodaya Yojana - National Rural Livelihood Mission (PIB backgrounder)",
        "publisher": _PIB + " (Ministry of Rural Development)",
        "url": "https://static.pib.gov.in/WriteReadData/userfiles/file/DeendayalAntyodayaYojana-NationalRuralLivelihoodMissionMGPN.pdf",
        "as_of": "31 December 2021 (backgrounder focused on Uttar Pradesh)",
        "summary": "Women's self-help groups in rural areas: savings, group loans without guarantee, "
                   "and support for livelihoods.",
        "audiences": ["homemaker"],
        "tags": "nrlm day-nrlm aajeevika self-help group shg women woman rural livelihood "
                "livelihoods loan mission homemaker",
    },
    # ------------------------------------------------------------ retired
    {
        "id": "pib-elderly",
        "short": "senior citizen schemes",
        "title": "Elderly in India: Population, Challenges, and Government Initiatives (PIB backgrounder)",
        "publisher": _PIB,
        "url": "https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/oct/doc20251028678601.pdf",
        "as_of": "28 October 2025",
        "summary": "An overview of the government's laws, schemes and helplines for senior citizens.",
        "audiences": ["retired"],
        "tags": "senior citizen citizens elderly old age retired retirement pension welfare "
                "maintenance helpline aged",
    },
    # ------------------------------------------------------------ everyone
    {
        "id": "pib-pmjdy",
        "short": "a Jan Dhan account",
        "title": "11 Years of PM Jan Dhan Yojana: Banking the Unbanked (PIB backgrounder)",
        "publisher": _PIB,
        "url": "https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/aug/doc2025827621301.pdf",
        "as_of": "27 August 2025",
        "summary": "A basic bank account for every unbanked adult, the starting point for direct "
                   "benefit transfers, insurance and pension schemes.",
        "audiences": ["general", "homemaker", "daily_wage", "student", "job_seeker"],
        "tags": "jan dhan pmjdy bank account banking unbanked financial inclusion rupay "
                "dbt direct benefit transfer savings",
    },
    {
        "id": "pmjdy-mission-document",
        "short": "a Jan Dhan account",
        "title": "Pradhan Mantri Jan Dhan Yojana: Mission Document",
        "publisher": "Department of Financial Services, Ministry of Finance, Government of India",
        "url": "https://pmjdy.gov.in/files/financial-Literacy/Mission-Document/PDF/English.pdf",
        "as_of": "mission document from the scheme's launch (2014); later rules may differ",
        "summary": "The original plan of the Jan Dhan financial-inclusion mission.",
        "audiences": ["general"],
        "tags": "jan dhan pmjdy mission financial inclusion bank account overdraft "
                "rupay insurance",
    },
]


#: Background reading on Wikipedia, per occupation key. Searched only when the
#: stored documents and the official registry have nothing; always labelled as
#: "background, not official". The lists are search queries, not facts.
WIKIPEDIA_TOPICS: Dict[str, List[str]] = {
    "student": ["National Scholarship Portal", "Pradhan Mantri Kaushal Vikas Yojana",
                "PM Internship Scheme", "Vidya Lakshmi education loan"],
    "farmer": ["Pradhan Mantri Kisan Samman Nidhi", "Pradhan Mantri Fasal Bima Yojana",
               "Kisan Credit Card"],
    "salaried": ["Employees' Provident Fund Organisation", "National Pension System",
                 "Atal Pension Yojana"],
    "daily_wage": ["Mahatma Gandhi National Rural Employment Guarantee Act",
                   "Pradhan Mantri Shram Yogi Maandhan", "e-Shram"],
    "self_employed": ["Pradhan Mantri Mudra Yojana", "Stand-Up India", "Startup India"],
    "homemaker": ["National Rural Livelihoods Mission", "Mahila Samman Savings Certificate",
                  "Pradhan Mantri Ujjwala Yojana"],
    "job_seeker": ["National Career Service", "Deen Dayal Upadhyaya Grameen Kaushalya Yojana",
                   "PM Internship Scheme", "National Apprenticeship Promotion Scheme"],
    "retired": ["Senior Citizens Savings Scheme", "Pradhan Mantri Vaya Vandana Yojana",
                "National Social Assistance Programme"],
    "general": ["Pradhan Mantri Jan Dhan Yojana", "Ayushman Bharat Yojana",
                "Welfare schemes in India"],
}


def is_allowed_url(url: str) -> bool:
    """Only https, only a listed host. No redirects out of the allowlist."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and (parsed.hostname or "") in ALLOWED_HOSTS
