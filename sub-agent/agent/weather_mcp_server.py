"""Built-in read-only weather MCP server backed by Open-Meteo."""

import asyncio
from datetime import datetime, timezone

import httpx
from mcp.server.mcpserver import MCPServer

server = MCPServer("weather")


async def fetch_weather(city: str) -> dict:
    city = city.strip()
    if not city or len(city) > 100:
        raise ValueError("请输入有效城市名称")
    async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        geo = await client.get("https://geocoding-api.open-meteo.com/v1/search", params={"name": city, "count": 1, "language": "zh"})
        geo.raise_for_status()
        places = geo.json().get("results") or []
        if not places:
            raise ValueError(f"未找到城市：{city}")
        place = places[0]
        forecast = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": place["latitude"], "longitude": place["longitude"],
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m",
                "timezone": "auto", "forecast_days": 1,
            },
        )
        forecast.raise_for_status()
        data = forecast.json()
    if not data.get("current"):
        raise ValueError("天气服务未返回当前天气")
    return {
        "city": place["name"], "country": place.get("country"),
        "current": data["current"], "units": data.get("current_units", {}),
        "source": "Open-Meteo", "source_url": "https://open-meteo.com/",
        "queried_at": datetime.now(timezone.utc).isoformat(),
    }


@server.tool()
async def get_weather(city: str) -> dict:
    """查询指定城市的实时天气，包括气温、湿度、降水、天气代码和风速。city 是城市名，如上海。"""
    return await fetch_weather(city)


if __name__ == "__main__":
    server.run(transport="stdio")
