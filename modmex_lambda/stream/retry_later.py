"""The signal a step raises when its work can't run now: kept free of heavy imports, so importing it loads nothing else."""


class RetryLater(Exception):
    """Raised by a step whose unit of work can't run now but will later: a lock another invocation holds, a resource
    still being created. Its record goes back to the source (``batchItemFailures``) with no fault and no error logged.
    A source that can't give records back (SNS, S3, a resubmission) fails the invocation instead."""
