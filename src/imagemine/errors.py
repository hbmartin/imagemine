"""Public exception hierarchy for the imagemine pipeline.

Pipeline internals raise these instead of calling ``sys.exit`` so the
pipeline can be used as a library; the CLI maps them to exit codes.
"""

from __future__ import annotations


class PipelineError(Exception):
    """Base class for all pipeline failures."""


class InputError(PipelineError):
    """The input image could not be resolved or validated."""


class ResizeError(PipelineError):
    """The input image could not be opened or resized."""


class DescriptionError(PipelineError):
    """Claude description generation failed."""


class GenerationError(PipelineError):
    """Gemini image generation failed."""
