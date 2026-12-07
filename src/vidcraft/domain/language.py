"""Language tags used on timeline text."""
from typing import Annotated

from pydantic import StringConstraints

DEFAULT_LANG = "en"  # Unset tag for legacy timeline data.
BCP47_PATTERN = r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{2,8})*$"
LanguageTag = Annotated[str, StringConstraints(strip_whitespace=True, pattern=BCP47_PATTERN)]
