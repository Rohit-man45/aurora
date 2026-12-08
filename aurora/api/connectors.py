"""Connectors: list them, and switch one on or off."""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException, Request

from aurora import accounts, connectors
from aurora.schemas import ConnectorUpdate

router = APIRouter(tags=["connectors"])


@router.get("/api/connectors")
def list_connectors(request: Request) -> List[Dict[str, Any]]:
    return connectors.listing(user_id=accounts.current_user_id(request))


@router.put("/api/connectors/{connector_id}")
def switch_connector(connector_id: str, req: ConnectorUpdate, request: Request) -> Dict[str, Any]:
    if connector_id not in connectors.CONNECTORS:
        raise HTTPException(status_code=404, detail="No connector with that id.")
    uid = accounts.current_user_id(request)
    connectors.set_on(connector_id, req.enabled, user_id=uid)
    return next(c for c in connectors.listing(user_id=uid) if c["id"] == connector_id)
