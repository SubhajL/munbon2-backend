"""
Gate Configuration API
Provides gate type and configuration information to other services
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from typing import List, Dict

from ..schemas.gate_control import GateConfigResponse, GateLocation
from ..services.gate_registry import GateRegistry, get_gate_registry
from .gates import get_gate_controller

# Part of the legacy gates surface (Wave 1.5, Decision 2): quarantined behind the
# same flag/controller state as /api/v1/gates/* — 503 while disabled.
router = APIRouter(
    prefix="/gates/config",
    tags=["gate-configuration"],
    dependencies=[Depends(get_gate_controller)],
)


def get_active_gate_registry(request: Request = None) -> GateRegistry:
    """Resolve runtime-owned GateRegistry in isolated mode (never process singleton)."""
    if request is not None and getattr(request.app.state, "isolated_runtime", False):
        registry = getattr(request.app.state, "gate_registry", None)
        if registry is None:
            raise HTTPException(status_code=503, detail="Gate registry not initialized")
        return registry
    if request is not None:
        registry = getattr(request.app.state, "gate_registry", None)
        if registry is not None:
            return registry
    return get_gate_registry()


@router.get("/all", response_model=Dict[str, Dict])
async def get_all_gate_configs(
    registry: GateRegistry = Depends(get_active_gate_registry),
):
    """Get configuration for all gates in the system"""
    return registry.gates


@router.get("/near-location", response_model=List[Dict])
async def get_gates_near_location(
    lat: float = Query(..., description="Latitude"),
    lon: float = Query(..., description="Longitude"),
    radius_km: float = Query(5.0, description="Search radius in kilometers"),
    registry: GateRegistry = Depends(get_active_gate_registry),
):
    """Find gates within a radius of a location"""
    return registry.get_gates_near_location(lat, lon, radius_km)


@router.get("/summary", response_model=Dict)
async def get_operational_summary(
    registry: GateRegistry = Depends(get_active_gate_registry),
):
    """Get summary of gate types and distribution"""
    return registry.get_operational_summary()


@router.get("/physical-markers", response_model=Dict[str, str])
async def get_all_physical_markers(
    registry: GateRegistry = Depends(get_active_gate_registry),
):
    """Get physical markers for all gates (for field teams)"""
    markers = {}

    for gate_id, gate_info in registry.gates.items():
        marker = gate_info.get("physical_markers")
        if marker:
            markers[gate_id] = marker

    return markers


@router.get("/scada-mapping", response_model=Dict[str, str])
async def get_scada_to_gate_mapping(
    registry: GateRegistry = Depends(get_active_gate_registry),
):
    """Get mapping of SCADA IDs to gate IDs"""
    return registry.scada_to_gate


@router.get("/type/{gate_type}", response_model=List[str])
async def get_gates_by_type(
    gate_type: str,
    registry: GateRegistry = Depends(get_active_gate_registry),
):
    """Get all gates of a specific type (automated/manual)"""
    if gate_type.lower() == "automated":
        return registry.get_automated_gates()
    elif gate_type.lower() == "manual":
        return registry.get_manual_gates()
    else:
        raise HTTPException(
            status_code=400,
            detail="Invalid gate type. Use 'automated' or 'manual'"
        )


@router.get("/zone/{zone}", response_model=List[Dict])
async def get_gates_by_zone(
    zone: int,
    registry: GateRegistry = Depends(get_active_gate_registry),
):
    """Get all gates in a specific zone with their types"""
    gate_ids = registry.get_gates_by_zone(zone)
    gates = []

    for gate_id in gate_ids:
        gate_info = registry.get_gate_info(gate_id)
        if gate_info:
            gates.append({
                "gate_id": gate_id,
                "name": gate_info["name"],
                "type": gate_info["type"],
                "location": gate_info["location"]
            })

    return gates


@router.get("/field-team/{team}/schedule/{day}", response_model=List[Dict])
async def get_field_team_gates(
    team: str,
    day: str,
    registry: GateRegistry = Depends(get_active_gate_registry),
):
    """Get gates assigned to a field team for a specific day"""
    if team.upper() == "TEAM_A":
        gates = registry.get_manual_gates()[:10]
    else:
        gates = registry.get_manual_gates()[10:20]

    gate_details = []
    for gate_id in gates:
        gate_info = registry.get_gate_info(gate_id)
        if gate_info:
            gate_details.append({
                "gate_id": gate_id,
                "name": gate_info["name"],
                "type": gate_info["type"],
                "location": gate_info["location"],
                "physical_markers": gate_info.get("physical_markers", ""),
                "operation_instructions": gate_info.get("manual_operation", {})
            })

    return gate_details


@router.get("/{gate_id}", response_model=GateConfigResponse)
async def get_gate_config(
    gate_id: str,
    registry: GateRegistry = Depends(get_active_gate_registry),
):
    """Get configuration for a specific gate"""
    gate_info = registry.get_gate_info(gate_id)
    if not gate_info:
        raise HTTPException(status_code=404, detail=f"Gate {gate_id} not found")

    return GateConfigResponse(
        gate_id=gate_id,
        name=gate_info["name"],
        type=gate_info["type"],
        location=GateLocation(**gate_info["location"]),
        zone=gate_info["zone"],
        width_m=gate_info["width_m"],
        max_opening_m=gate_info["max_opening_m"],
        max_flow_m3s=gate_info["max_flow_m3s"],
        calibration=gate_info["calibration"],
        scada_id=gate_info.get("scada_id"),
        physical_markers=gate_info.get("physical_markers"),
        fallback_manual=gate_info.get("fallback_manual", False),
        manual_operation=gate_info.get("manual_operation")
    )
