"""Connectors: list them, and switch one on or off."""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException

from aurora import connectors
from aurora.schemas import ConnectorUpdate

router = APIRouter(tags=["connectors"])


@router.get("/api/connectors")
def list_connectors() -> List[Dict[str, Any]]:
    return connectors.listing()


@router.put("/api/connectors/{connector_id}")
def switch_connector(connector_id: str, req: ConnectorUpdate) -> Dict[str, Any]:
    if connector_id not in connectors.CONNECTORS:
        raise HTTPException(status_code=404, detail="No connector with that id.")
    connectors.set_on(connector_id, req.enabled)
    return next(c for c in connectors.listing() if c["id"] == connector_id)
