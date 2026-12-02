"""The runners' control API (../agents/runner/src/control.ts), Bearer RUNTIME_TOKEN.

- HUB_LAUNCHER_URL: the runtime that runs the agents made in Studio (on AWS the cloud runtime,
  RUNNER_MODE=cloud). Studio registers an agent with its files and the Hub deploys it at once
  (`POST /deploy {id, files}`: its card is live before anyone connects it); connecting it launches
  it with its token, the person's settings and the connection id (`POST /launch`); new settings go
  to `PUT /agents/<id>/settings`; disconnecting stops it (`DELETE /launch/<id>`, the card stays);
  removing the agent removes it (`DELETE /deploy/<id>`). People's chats go to `POST /chat`.
- HUB_HOME_RUNNER_URL: the home's runner (LG Home Agent); the Hub reaches it only for chats.
A failed call never undoes what the Hub decided: it is reported (`launch`, `deploy`), and logged
without tokens, settings or chat text.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

log = logging.getLogger("agenthub.runtime")

NOT_DEPLOYED = "not deployed"


def _failed(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        return f"failed: HTTP {e.response.status_code}"
    return f"failed: {e.__class__.__name__}"


class RuntimeClient:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    @property
    def base_url(self) -> str:
        return str(self._client.base_url).rstrip("/")

    @classmethod
    def connect(
        cls, base_url: str, token: str, transport: httpx.BaseTransport | None = None
    ) -> RuntimeClient:
        return cls(
            httpx.Client(
                base_url=base_url.rstrip("/"),
                headers={"Authorization": f"Bearer {token}"},
                transport=transport,
                timeout=10,
            )
        )

    def _do(self, what: str, agent_id: str, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            r = self._client.request(method, path, **kw)
            r.raise_for_status()
            return r
        except httpx.HTTPError as e:
            log.warning("runtime: %s %s failed: %s", what, agent_id, _failed(e))
            raise

    def deploy(self, agent_id: str, files: dict[str, str]) -> str:
        try:
            self._do("deploy", agent_id, "POST", "/deploy", json={"id": agent_id, "files": files})
        except httpx.HTTPError as e:
            return _failed(e)
        return "deployed"

    def undeploy(self, agent_id: str) -> str:
        try:
            self._do("undeploy", agent_id, "DELETE", f"/deploy/{agent_id}")
        except httpx.HTTPError as e:
            return _failed(e)
        return "removed"

    def launch(
        self, agent_id: str, token: str, settings: dict[str, str], connection_id: str | None
    ) -> str:
        body: dict[str, Any] = {"id": agent_id, "token": token, "settings": settings}
        if connection_id:
            body["connection_id"] = connection_id
        try:
            self._do("start", agent_id, "POST", "/launch", json=body)
        except httpx.HTTPStatusError as e:
            return NOT_DEPLOYED if e.response.status_code == 404 else _failed(e)
        except httpx.HTTPError as e:
            return _failed(e)
        return "started"

    def stop(self, agent_id: str) -> str:
        try:
            self._do("stop", agent_id, "DELETE", f"/launch/{agent_id}")
        except httpx.HTTPError as e:
            return _failed(e)
        return "stopped"

    def put_settings(self, agent_id: str, settings: dict[str, str]) -> str:
        try:
            self._do(
                "settings",
                agent_id,
                "PUT",
                f"/agents/{agent_id}/settings",
                json={"settings": settings},
            )
        except httpx.HTTPStatusError as e:
            return "not running" if e.response.status_code in (404, 409) else _failed(e)
        except httpx.HTTPError as e:
            return _failed(e)
        return "delivered"

    def chat(self, body: dict[str, Any], timeout: float = 180) -> str:
        """One chat turn; raises httpx errors (the caller tells the person why)."""
        r = self._client.post("/chat", json=body, timeout=timeout)
        r.raise_for_status()
        return str(r.json().get("reply") or "")

    def run(self, agent_id: str) -> httpx.Response:
        return self._client.post(f"/run/{agent_id}", timeout=60)

    def custom(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        """The home's custom agents (agents/runner custom.ts): its status and JSON as they came.
        Raises httpx errors when the home cannot be reached. The home reads a card for up to 5 s."""
        r = self._client.request(method, path, json=body, timeout=20)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None

    def close(self) -> None:
        self._client.close()


class StudioFiles:
    """Studio's GET /drafts/{id}/files with the runtime token: an approved agent's files, to deploy
    it again when the runtime lost it (a restart in the cloud, where no disk is shared)."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    @classmethod
    def connect(
        cls, base_url: str, token: str, transport: httpx.BaseTransport | None = None
    ) -> StudioFiles:
        return cls(
            httpx.Client(
                base_url=base_url.rstrip("/"),
                headers={"Authorization": f"Bearer {token}"},
                transport=transport,
                timeout=10,
            )
        )

    def get(self, draft_id: str) -> dict[str, str] | None:
        try:
            r = self._client.get(f"/drafts/{draft_id}/files")
            r.raise_for_status()
            files = r.json().get("files")
        except (httpx.HTTPError, ValueError, AttributeError) as e:
            log.warning("studio: files of draft %s not available: %s", draft_id, _failed(e))
            return None
        if not isinstance(files, dict) or not all(isinstance(v, str) for v in files.values()):
            return None
        return files

    def close(self) -> None:
        self._client.close()
