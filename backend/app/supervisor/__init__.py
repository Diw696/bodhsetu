"""The BodhSetu Supervisor's audit trail: every coordinated AI operation and
the application events it reacts to, recorded once, without personal data.

The coordination itself lives where each workflow already runs:

* Ask           -- ``backend/app/agents/orchestrator.Supervisor`` (intent -> plan ->
                   specialists -> verification -> composed answer)
* Impact        -- ``backend/app/impact/pipeline.run_pipeline`` (compare -> change
                   intelligence -> groups -> personal impact -> evidence check -> explain)
* Discovery     -- ``backend/app/discovery/service`` (search -> filter -> verify -> ingest)

Each of those hands its finished trace to :func:`record_run`, so one admin view
shows them all in one shape (:class:`RunRecord`).
"""
