import logging

from pydantic import ValidationError

from ..models.schemas import PageExtract
from ..providers import Provider, ProviderError

log = logging.getLogger("uvicorn.error")

INSTRUCTIONS = """You are transcribing one page of a school maths textbook from the attached image.
Split the page into topics. For each topic give a short title and its content as Markdown,
with all maths in LaTeX between $...$ (inline) or $$...$$ (display). Keep explanations and
definitions, then put worked examples under a '### Worked examples' heading and exercises
under '### Exercises'. Transcribe faithfully; do not solve or add anything.
Check every minus sign, including one inside a root, bracket or fraction.
Use no HTML or entities such as &nbsp;. Copy every exercise question completely, with its number
and sub-part labels, one sub-part per line.
Topic titles are plain text with no LaTeX. The maths is displayed with KaTeX, so do not use
\\multicolumn, \\cline or other commands it lacks; lay out long division as a simple array
with \\hline.
A page often continues an exercise from the page before. Put every numbered question the student
must do under '### Exercises' with its number, even if the page has no exercise heading.
Put each part of the page in one topic only; never repeat it.
If part of the page cannot be read, write [unreadable] at that spot and describe it in
'unreadable'. Never guess a number or symbol. If there is no maths content, return no topics."""


def extract_page(provider: Provider, image: bytes) -> PageExtract:
    for attempt in range(2):
        reply = provider.generate_json("extract", INSTRUCTIONS, {}, PageExtract.model_json_schema(), image)
        try:
            return PageExtract.model_validate(reply)
        except ValidationError as exc:
            log.warning("Page reply did not fit the format: %s", exc.errors()[0]["msg"])
            if attempt:
                raise ProviderError("The model's reply did not match the expected format. Try again.") from exc
