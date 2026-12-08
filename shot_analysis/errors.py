"""Exception types raised by the pipeline."""


class VideoAnalysisError(RuntimeError):
    """Base class for recoverable pipeline failures."""


class VideoReadError(VideoAnalysisError):
    """The video could not be opened or contains no frames."""


class RateLimitExhausted(VideoAnalysisError):
    """The LLM provider's daily quota is used up; retrying will not help."""
