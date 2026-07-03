import pathlib

DEFAULT_DESCRIPTION_MODEL = "claude-sonnet-4-6"
DEFAULT_IMAGE_MODEL = "gemini-3-pro-image-preview"
DEFAULT_DB_PATH = pathlib.Path.home() / ".imagemine.db"

IMAGE_SUFFIXES = frozenset(
    {".gif", ".heic", ".heif", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"},
)

# (input, output) USD per million tokens, matched by substring of the model
# name. Used for the estimated cost column in --history.
CLAUDE_PRICING_PER_MTOK: dict[str, tuple[float, float]] = {
    "haiku": (1.00, 5.00),
    "sonnet": (3.00, 15.00),
    "opus": (5.00, 25.00),
    "fable": (10.00, 50.00),
    "mythos": (10.00, 50.00),
}
