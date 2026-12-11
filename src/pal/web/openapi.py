"""Print the OpenAPI schema of the frontend's `/api`, for generating TypeScript types.

    uv run python -m pal.web.openapi > frontend/openapi.json

Routes don't touch the engine until they are called, so no config is needed.
"""

from __future__ import annotations

import json
from typing import Any, cast

from fastapi import FastAPI

from . import api, auth


def schema() -> dict[str, Any]:
    app = FastAPI(title="pal")
    app.include_router(auth.build_router(cast(Any, None)))
    app.include_router(api.build_visits_router(cast(Any, None)))
    app.include_router(api.build_router(cast(Any, None)))
    return app.openapi()


if __name__ == "__main__":
    print(json.dumps(schema(), indent=1, sort_keys=True))
