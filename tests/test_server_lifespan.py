"""``create_app`` runs its startup and shutdown steps from one lifespan (#2940).

``on_event`` is deprecated in FastAPI and warned twice per registration, about
twelve warnings for every app built.
"""

from __future__ import annotations

import warnings

from starlette.testclient import TestClient

from pyrite.config import PyriteConfig, Settings
from pyrite.server.api import create_app


def _config(tmp_path) -> PyriteConfig:
    return PyriteConfig(
        settings=Settings(index_path=tmp_path / "index.db", prewarm_embeddings=True)
    )


def test_building_an_app_raises_no_on_event_deprecation(tmp_path):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        create_app(_config(tmp_path))
    assert [str(w.message) for w in caught if "on_event" in str(w.message)] == []


def test_the_lifespan_runs_the_steps_in_order(tmp_path):
    app = create_app(_config(tmp_path))
    ran: list[str] = []

    def recorder(name):
        async def step():
            ran.append(name)

        return step

    for steps in (app.state.pyrite_startup, app.state.pyrite_shutdown):
        steps[:] = [recorder(step.__name__) for step in steps]

    with TestClient(app):
        assert ran == [
            "_prewarm_embedding_model",
            "_drain_embed_queue_on_startup",
            "_scrub_workspace_remotes",
            "_bind_websocket_loop",
            "_start_socket_credential_lifetime",
        ]
        ran.clear()
    assert ran == ["_unbind_websocket_loop"]
