
from __future__ import annotations

import pathlib
import sys
import tempfile
import time
from typing import TYPE_CHECKING, NamedTuple

import anthropic
from anthropic.types.beta import BetaTextBlock

from ._constants import DEFAULT_DESCRIPTION_MODEL
from ._db import avg_duration_ms, update_run
from .errors import DescriptionError

DEFAULT_MODEL = DEFAULT_DESCRIPTION_MODEL

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

    from PIL import Image

PROMPT = """
You are a surrealist writer and visual director. Look at this photo carefully, the specific details matter.
(e.g. the dog's motivations, expression, body language, and surroundings.)
Before writing, identify the single funniest true thing about this specific photo. Build everything from that.

A few hours after this photo was taken, something fun and crazy happened!
Write a short, punchy story (about 3 sentences) about what happened.
The story should be fun and uplifting. Never include negative or scary elements.

Rules:
- The twist must be specific to what's actually in the photo, not generic
- The main subject(s) should be the cause of the chaos, not the victim of it
- It should be funny and strange, not spooky or epic
- At least one sentence must be completely unexpected
- Give the subject (dog) an unexpectedly specific internal monologue (not "he was excited" — "he had been planning this since Tuesday")
- Include one detail that is weirdly mundane amid the chaos
- The final sentence should land like a punchline

Begin the story mid-action, not with setup.

After the story, output a section starting with "IMAGE:"
This section describes the single most creative or hilarious moment from the scene.

Rules for the IMAGE description:
- If the scene is absurd, lean into contrast: pair the chaos with one completely unbothered bystander
- Describe the subject's face as if it's a human actor hitting their best moment
- Add a foreground detail that frames the chaos
- Describe only what a camera would literally capture at that instant
- Be specific: include e.g. expressions and absurd physical details
- Include hyper-specific details that make the scene come alive. More detail is better.
- Provide context and intent: explain the purpose of the image.
- For complex scenes with many elements, break down steps
- Use photographic and cinematic language to control the composition.
"""


class DescriptionResult(NamedTuple):
    """A generated description plus its token usage."""

    text: str
    input_tokens: int | None
    output_tokens: int | None


def describe_image(  # noqa: PLR0913
    image: Image.Image,
    temperature: float = 2.0,
    *,
    api_key: str | None = None,
    model: str = DEFAULT_MODEL,
    story: str | None = None,
    prompt_suffix: str | None = None,
    debug: bool = False,
) -> DescriptionResult:
    client = anthropic.Anthropic(api_key=api_key)

    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
        image.save(tmp, format="JPEG")
        tmp_path = pathlib.Path(tmp.name)

    uploaded = client.beta.files.upload(
        file=tmp_path,
        betas=["files-api-2025-04-14"],
    )
    tmp_path.unlink(missing_ok=True)

    prompt = PROMPT
    if story:
        prompt = f"{prompt}\n\nIncorporate this information into your scene and story:\n{story}"
    if prompt_suffix:
        prompt = f"{prompt}\n\n{prompt_suffix}"

    if debug:
        print(f"[DEBUG] Description prompt:\n{prompt}", file=sys.stderr)

    try:
        response = client.beta.messages.create(
            model=model,
            max_tokens=1024,
            temperature=temperature,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "file",
                                "file_id": uploaded.id,
                            },
                        },
                        {
                            "type": "text",
                            "text": prompt,
                        },
                    ],
                },
            ],
            betas=["files-api-2025-04-14"],
        )
    finally:
        client.beta.files.delete(uploaded.id, betas=["files-api-2025-04-14"])

    usage = getattr(response, "usage", None)
    input_tokens = getattr(usage, "input_tokens", None)
    output_tokens = getattr(usage, "output_tokens", None)
    for block in response.content:
        if isinstance(block, BetaTextBlock):
            return DescriptionResult(block.text, input_tokens, output_tokens)
    msg = "No text block found in response"
    raise TypeError(msg)


def _get_description(  # noqa: PLR0913
    conn: sqlite3.Connection,
    run_id: int,
    image: Image.Image,
    *,
    desc_temp: float,
    api_key: str,
    model: str = DEFAULT_MODEL,
    story: str | None = None,
    prompt_suffix: str | None = None,
    people_names: list[str] | None = None,
    debug: bool = False,
    log: Callable[[str], None],
) -> str:
    """Return a description, freshly generated."""
    if people_names:
        people_str = f"Characters in the photo: {', '.join(people_names)}"
        prompt_suffix = (
            f"{prompt_suffix}\n\n{people_str}" if prompt_suffix else people_str
        )

    avg = avg_duration_ms(conn, "desc_gen_ms")
    avg_str = f" (avg time: {avg / 1000:.1f}s)" if avg is not None else ""
    log(f"Generating storyline with Claude...{avg_str}")
    t0 = time.monotonic()
    try:
        result = describe_image(
            image,
            temperature=desc_temp,
            api_key=api_key,
            model=model,
            story=story,
            prompt_suffix=prompt_suffix,
            debug=debug,
        )
    except Exception as e:
        msg = f"Description generation failed: {e}"
        raise DescriptionError(msg) from e
    desc_gen_ms = round((time.monotonic() - t0) * 1000)
    token_fields: dict[str, int] = {}
    if result.input_tokens is not None:
        token_fields["desc_input_tokens"] = result.input_tokens
    if result.output_tokens is not None:
        token_fields["desc_output_tokens"] = result.output_tokens
    update_run(
        conn,
        run_id,
        generated_description=result.text,
        description_model_name=model,
        desc_temp=desc_temp,
        desc_gen_ms=desc_gen_ms,
        **token_fields,
    )
    return result.text
