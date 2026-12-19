"""L2 Validation & data health: link summary rows to holdings, detect issues, apply decisions.

Entry point: :func:`quality.run.validate`. Principle: data is never changed silently; every
change is an :class:`quality.issues.Issue` with a decision (default or user override).
"""
