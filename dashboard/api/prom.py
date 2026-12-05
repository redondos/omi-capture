from __future__ import annotations

import json
import re
from datetime import datetime
import urllib.parse
import urllib.request


class Prom:
    def __init__(self, base: str | None, timeout: float = 3.0, opener=urllib.request.urlopen) -> None:
        self.base = base.rstrip("/") if base else None
        self.timeout = timeout
        self.opener = opener

    def _get(self, path: str, params: dict) -> dict | None:
        if not self.base:
            return None
        url = f"{self.base}{path}?{urllib.parse.urlencode(params)}"
        try:
            with self.opener(url, timeout=self.timeout) as r:
                body = json.loads(r.read())
        except (OSError, ValueError):
            return None
        return body.get("data") if body.get("status") == "success" else None

    def scalar(self, query: str) -> float | None:
        data = self._get("/api/v1/query", {"query": query})
        if not data or not data.get("result"):
            return None
        return float(data["result"][0]["value"][1])

    def series(self, query: str, start: float, end: float, step: int) -> list[list[float]] | None:
        data = self._get("/api/v1/query_range", {"query": query, "start": start, "end": end, "step": step})
        if data is None:
            return None
        if not data.get("result"):
            return []
        return [[float(t), float(v)] for t, v in data["result"][0]["values"]]

    def alerts(self) -> list[dict] | None:
        data = self._get("/api/v1/alerts", {})
        if data is None:
            return None
        out = []
        for a in data.get("alerts") or []:
            labels = a.get("labels") or {}
            if a.get("state") != "firing":
                continue
            if labels.get("namespace") != "omi" and not labels.get("alertname", "").startswith("Omi"):
                continue
            out.append({"name": labels.get("alertname"), "severity": labels.get("severity", "warning"),
                        "summary": (a.get("annotations") or {}).get("summary", ""),
                        "since": rfc3339(a.get("activeAt"))})
        return out


def rfc3339(value: str | None) -> float | None:
    if not value:
        return None
    trimmed = re.sub(r"(\.\d{6})\d+", r"\1", value).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(trimmed).timestamp()
    except ValueError:
        return None
