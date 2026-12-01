from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from dss.core.forms.models import FormRecords
from dss.core.settlement.ask_state import StoredAsk


class SessionState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    forms: FormRecords = {}
    # Every ask the session holds, open or answered (#263).
    asks: tuple[StoredAsk, ...] = ()
