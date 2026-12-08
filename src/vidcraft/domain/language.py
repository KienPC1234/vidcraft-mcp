"""Language tags used on timeline text."""
import re
from typing import Annotated

from pydantic import StringConstraints

DEFAULT_LANG = "en"  # Unset tag for legacy timeline data.
BCP47_PATTERN = r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{2,8})*$"
LanguageTag = Annotated[str, StringConstraints(strip_whitespace=True, pattern=BCP47_PATTERN)]


def normalize_tag(value: str) -> str:
    """Normalize the casing of the project's accepted BCP-47 tags."""
    tag = value.strip()
    if not re.fullmatch(BCP47_PATTERN, tag):
        raise ValueError("language must be a BCP-47 tag")
    primary, *parts = tag.split("-")
    return "-".join([primary.lower(), *(
        part.title() if len(part) == 4 and part.isalpha() else
        part.upper() if len(part) == 2 and part.isalpha() else part.lower()
        for part in parts)])
