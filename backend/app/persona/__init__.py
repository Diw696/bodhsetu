"""Persona memory: what a user told us, and what the rules say follows from it.

``facts`` reads statements out of chat messages (rules, no model).
``rules`` decides eligibility from facts, each condition quoted from its source.
``repository`` stores facts per account. ``api`` exposes both.

Saved facts are used on this machine only: they are never put into a prompt or
sent to any outside service.
"""
