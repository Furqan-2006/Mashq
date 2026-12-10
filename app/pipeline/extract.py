from pydantic import ValidationError

from ..models.schemas import PageExtract
from ..providers import Provider, ProviderError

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
If part of the page cannot be read, write [unreadable] at that spot and describe it in
'unreadable'. Never guess a number or symbol. If there is no maths content, return no topics."""


def extract_page(provider: Provider, image: bytes) -> PageExtract:
    reply = provider.generate_json("extract", INSTRUCTIONS, {}, PageExtract.model_json_schema(), image)
    try:
        return PageExtract.model_validate(reply)
    except ValidationError as exc:
        raise ProviderError("The model's reply did not match the expected format. Try again.") from exc
