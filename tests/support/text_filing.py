from __future__ import annotations

from dss.orchestration.session import Session
from dss.orchestration.text_filing import TextFiling


async def files_nothing(*_: object, session: Session, **__: object) -> TextFiling:
    """For a test that is not about filing a form asked in text."""

    return TextFiling(filed=(), records=session.forms)
