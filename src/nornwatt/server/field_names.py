"""The API's JSON answers with currency-neutral field names (``core/field_names``)."""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from ..core.field_names import neutral


class NeutralJSONResponse(JSONResponse):
    """The API's JSON answer, with the outward field names."""

    def render(self, content: Any) -> bytes:
        return super().render(neutral(content))
