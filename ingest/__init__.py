"""L1 Ingestion: workbook -> clean ``transactions_df`` + ``funds_meta_df`` + ingestion report.

Entry point: :func:`ingest.pipeline.ingest`. This package parses and classifies only; it never
fixes, dedupes or judges data (that is L2's job).
"""

from __future__ import annotations


class IngestError(Exception):
    """Raised when a workbook cannot be ingested.

    Messages are plain English and never contain cell values from discarded columns.
    """


__all__ = ["IngestError"]
