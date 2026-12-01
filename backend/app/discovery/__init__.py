"""Policy Discovery: find official government documents, verify them, add them.

    search     curated registry (always) + Tavily restricted to government domains (when keyed)
    filter     only https URLs on government hosts survive; everything else is REJECTED
    verify     fetch through an SSRF-guarded client, confirm a real PDF with text,
               read title / date / reference / authority from the document itself
    add        the existing ingestion pipeline, as a new document or a newer
               version of one the person already has

A search hit is never "verified" by being found. See ``status.py`` for the
lifecycle and ``backend/docs/POLICY_DISCOVERY.md`` for the design.
"""
