"""Direct read-only HTTP API for configured market quote sources."""

from fastapi import APIRouter, HTTPException, Query

from ..tools.market_quotes import MarketDataError, MarketQuotesService

router = APIRouter(prefix="/api/v1/market", tags=["market-data"])
market_quotes_service = MarketQuotesService()


async def _fetch(symbols: list[str], include_fx: bool = False):
    try:
        return await market_quotes_service.fetch(symbols, include_fx=include_fx)
    except MarketDataError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.message}) from exc


@router.get("/gold")
async def get_gold(include_fx: bool = Query(default=False)):
    return await _fetch(["XAU"], include_fx)


@router.get("/silver")
async def get_silver(include_fx: bool = Query(default=False)):
    return await _fetch(["XAG"], include_fx)


@router.get("/usd-cny")
async def get_usd_cny():
    result = await market_quotes_service.fetch_fx()
    if result.get("status") == "failure":
        return {"success": False, **result}
    return {"success": True, **result}


@router.get("/precious-metals")
async def get_precious_metals(include_fx: bool = Query(default=True)):
    return await _fetch(["XAU", "XAG"], include_fx)
