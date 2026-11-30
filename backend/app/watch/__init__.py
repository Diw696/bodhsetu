"""Policy Watch: an agent workflow that notices a new issue of a followed policy.

    Watcher -> Reader -> Comparator -> Verifier -> Explainer -> Matcher -> Notifier

Only the Explainer uses a language model, and the Verifier checks what it wrote.
The others are ordinary code, which is why their results can be trusted. Alerts
stay inside the app and go only to accounts that chose to follow the document.
"""
