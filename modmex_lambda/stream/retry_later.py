"""The signal a step raises when its work can't run now: kept free of heavy imports, so importing it loads nothing else."""


class RetryLater(Exception):
    """Raised by a step whose unit of work can't run now but will later: a lock another invocation holds, a resource
    still being created. Its record goes back to the source (``batchItemFailures``) with no fault and no error logged.
    Raise it inside a rule's steps (``faulty``), never outside them. Where nothing can give records back (SNS, S3,
    reporting off, a resubmission, ``run`` without a source) it is a fault like any other."""
