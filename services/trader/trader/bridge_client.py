"""Cliente das rotas de ordem da ponte MT5."""

from datetime import UTC, datetime

import httpx


class OrderError(Exception):
    """A ponte respondeu que não: nada foi executado, salvo se `uncertain`."""

    def __init__(self, message: str, uncertain: bool = False):
        super().__init__(message)
        self.uncertain = uncertain


class BridgeClient:
    def __init__(self, base_url: str, token: str, client: httpx.Client | None = None):
        self.client = client or httpx.Client(
            base_url=base_url, headers={"X-Bridge-Token": token}, timeout=httpx.Timeout(90, connect=10)
        )

    def _call(self, method: str, path: str, **kw) -> dict:
        try:
            r = self.client.request(method, path, **kw)
        except httpx.ConnectError as e:
            raise OrderError(f"não consegui falar com a ponte na VPS Windows: {e}") from e
        except httpx.HTTPError as e:
            # O pedido pode ter chegado: não dá para saber se a ordem saiu.
            raise OrderError(f"a ponte não respondeu ({e!r})", uncertain=method == "POST") from e
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.is_success:
            return body
        if r.status_code in (404, 501) and "error" not in body or body.get("error") == "rota não encontrada":
            raise OrderError("a ponte na VPS Windows está na versão antiga; rode o update.ps1 nela")
        uncertain = method == "POST" and r.status_code >= 500 and r.status_code != 503
        raise OrderError(body.get("error") or f"HTTP {r.status_code}", uncertain=uncertain)

    def health(self) -> dict:
        return self._call("GET", "/health")

    def positions(self) -> list[dict]:
        return self._call("GET", "/positions")["positions"]

    def deals(self, start: datetime, end: datetime) -> list[dict]:
        params = {"start": start.astimezone(UTC).isoformat(), "end": end.astimezone(UTC).isoformat()}
        return self._call("GET", "/deals", params=params)["deals"]

    def order(self, order_id: str, root: str, side: str, volume: int, sl: float, tp: float = 0) -> dict:
        body = {"id": order_id, "root": root, "side": side, "volume": volume, "sl": sl, "tp": tp}
        return self._call("POST", "/order", json=body)["position"]

    def move_stop(self, ticket: int, sl: float) -> dict:
        """Aproxima o stop da posição (preço). A ponte nunca afasta; se o preço já passou, fecha."""
        return self._call("POST", "/stop", json={"ticket": ticket, "sl": sl})

    def close(self, root: str | None = None) -> list[int]:
        return self._call("POST", "/close", json={"root": root} if root else {})["closed"]
