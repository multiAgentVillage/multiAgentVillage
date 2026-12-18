"""Read-only HTTP endpoints for registered static grid maps. 规范位置：app.maps.api。"""
from typing import Annotated

from fastapi import APIRouter, Path

from app.kernel.contract_types import ContractModel
from app.maps.maps import MapPublicView, MapSummary, get_map_public_view, list_maps

router = APIRouter(tags=["maps"])
MapID = Annotated[str, Path(min_length=1, max_length=128)]


class MapList(ContractModel):
    items: tuple[MapSummary, ...]


@router.get("/maps", response_model=MapList)
async def get_maps() -> MapList:
    return MapList(items=list_maps())


@router.get("/maps/{map_id}", response_model=MapPublicView)
async def get_map(map_id: MapID) -> MapPublicView:
    return get_map_public_view(map_id)
