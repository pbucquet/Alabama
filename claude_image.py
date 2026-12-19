"""
claude_image.py — simple symbolic illustrations drawn by Claude.

Claude has no image generator. It writes the drawing as SVG code, sees its own
render once, corrects it, and the result is converted to a JPEG. The style is set by
assets/instagram_style_reference.svg plus the instance's context/image_style.md.
"""

from __future__ import annotations

import base64
import io
import logging
import os
import random
import re
import xml.etree.ElementTree as ET

from shared import models as shared_models

log = logging.getLogger(__name__)

SIZE = 1080
_REFERENCE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "instagram_style_reference.svg")
_FORBIDDEN_TAGS = {"script", "image", "foreignObject", "text", "style", "a", "animate", "set"}

# Each drawing is offered a few of these at random. Given the whole list, Claude
# kept choosing bowls and vases.
_OBJECTS = (
    "shell", "standing stone", "clay bowl", "nest", "feather", "fallen leaf", "bare branch", "tree root",
    "egg", "small flame", "pool of water", "winding path in sand", "stone threshold", "folded sheet of paper",
    "coil of thread", "old key", "distant mountain", "stone spiral", "seed pod", "balanced pebbles",
    "dried flower", "paper boat", "candle", "acorn", "closed book", "labyrinth traced in sand",
)

_RULES = """You are an illustrator. You draw calm, finished square illustrations as one self-contained SVG.

THE SCENE — keep it very simple:
- ONE natural or symbolic object as the focal point, resting in a wide empty space.
- At most ONE quiet secondary element (moon, sun, star, ripples, horizon, shadow).
- At least two thirds of the picture stays empty.
- Choose the object from the list given with the story.
- Never: people, faces, hands, bodies, animals, rooms, furniture, devices, screens, robots, network diagrams, arrows, text, letters, logos.
- Suggest the psychological idea behind the story. Do not illustrate the news literally.

STYLE:
- Follow the reference SVG: same paper and sand grain, warm light, muted palette, fine lines, soft shadow, thin frame.
- Choose a DIFFERENT object and composition from the reference. Do not draw a sprouting seed again unless the story is about growth.

TECHNICAL:
- viewBox="0 0 1080 1080", width and height 1080. Shapes, gradients, masks and filters only.
- No <text>, <image>, <script>, <style>, <foreignObject>, animation, or external links.
- Use feDisplacementMap only on small shapes, with a scale of 3 or less. On large areas it leaves patches.
- Keep it under 20 KB. Return ONLY the SVG."""


def check_svg(svg: str) -> None:
    """Raise ValueError unless the SVG is well formed, self-contained and square."""
    if re.search(r"<!(DOCTYPE|ENTITY)", svg, re.IGNORECASE):
        raise ValueError("SVG contains a document type or entity")
    try:
        root = ET.fromstring(svg)
    except ET.ParseError as e:
        raise ValueError(f"SVG is not well formed: {e}") from e
    if root.tag.split("}")[-1] != "svg" or (root.get("viewBox") or "").split() != ["0", "0", str(SIZE), str(SIZE)]:
        raise ValueError("SVG is not a 1080 x 1080 drawing")
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag in _FORBIDDEN_TAGS:
            raise ValueError(f"SVG contains <{tag}>")
        for name, value in el.attrib.items():
            if name.split("}")[-1] == "href" and not value.startswith("#"):
                raise ValueError("SVG links to something outside itself")
            if re.search(r"url\(\s*['\"]?(?!['\"]?#)", value):
                raise ValueError("SVG loads something from outside itself")


def render_png(svg: str) -> bytes:
    import resvg_py

    return bytes(resvg_py.svg_to_bytes(svg_string=svg, width=SIZE))


def to_jpeg(png: bytes) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.open(io.BytesIO(png)).convert("RGB").save(out, "JPEG", quality=92)
    return out.getvalue()


def _ask(client, system: str, content: list) -> str:
    with client.messages.stream(
        model=shared_models.model("best"),
        max_tokens=64000,
        system=system,
        messages=[{"role": "user", "content": content}],
        extra_body={"output_config": {"effort": "high"}},
    ) as stream:
        response = stream.get_final_message()
    match = re.search(r"<svg.*</svg>", shared_models.response_text(response), re.DOTALL)
    if not match:
        raise ValueError(f"no complete SVG in Claude's answer (stop_reason={response.stop_reason})")
    check_svg(match.group(0))
    return match.group(0)


def draw(story: dict, image_style: str, client) -> bytes:
    """Return a JPEG illustrating the story. Raises if no valid drawing was produced."""
    with open(_REFERENCE, encoding="utf-8") as f:
        reference = f.read()
    system = f"{_RULES}\n\nREFERENCE SVG:\n{reference}"
    if image_style:
        system += (
            "\n\nVISUAL IDENTITY GUIDELINES (the rules above win where they differ):\n" + image_style
        )
    subject = (
        f"STORY\nTitle: {story.get('title') or story.get('subject', '')}\nSummary: {story.get('summary', '')}\n\n"
        f"OBJECTS — pick the one that best fits the story: {', '.join(random.sample(_OBJECTS, 6))}"
    )

    try:
        svg = _ask(client, system, [{"type": "text", "text": subject}])
    except ValueError as e:
        log.warning(f"First drawing rejected ({e}) — trying once more.")
        svg = _ask(client, system, [{"type": "text", "text": subject}])
    png = render_png(svg)

    # One correction pass. If it fails, the first drawing is still usable.
    try:
        better = _ask(client, system, [
            {"type": "image", "source": {
                "type": "base64", "media_type": "image/png", "data": base64.b64encode(png).decode(),
            }},
            {"type": "text", "text": (
                f"{subject}\n\nAbove is the render of your SVG below. Look at it as an art director. "
                "Is the object recognisable at a glance, well drawn and well placed? Remove anything "
                "clumsy or unnecessary, fix every weakness, and return the complete SVG.\n\n" + svg
            )},
        ])
        png = render_png(better)
    except Exception as e:
        log.warning(f"Correction pass failed ({e}) — keeping the first drawing.")

    jpeg = to_jpeg(png)
    log.info(f"Illustration drawn by Claude ({len(jpeg)} bytes)")
    return jpeg
