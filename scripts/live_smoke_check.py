"""Live HTTP + Authenticated WebSocket smoke check against http://127.0.0.1:8000."""
import asyncio
import json
import sys
import httpx
import websockets

BASE = "http://127.0.0.1:8000"


async def main():
    urls = [
        "/health",
        "/api/impact/summary",
        "/",
        "/company.html",
        "/retailer.html",
        "/admin.html",
        "/docs",
        "/reports/demand_evaluation.png",
    ]
    async with httpx.AsyncClient(base_url=BASE, timeout=10.0) as client:
        for u in urls:
            r = await client.get(u)
            assert r.status_code == 200, f"FAILED {u}: {r.status_code}"
            print(f"HTTP 200 {u} ({len(r.content)} bytes)")

        # Login to get JWT for live WebSocket check
        login = await client.post(
            "/api/auth/login",
            json={"email": "manager@abcdairy.com", "password": "Dairy123!"},
        )
        assert login.status_code == 200, login.text
        token = login.json()["access_token"]

        ws_base = BASE.replace("http://", "ws://").replace("https://", "wss://")
        ws_url = f"{ws_base}/ws/live?token={token}"
        async with websockets.connect(ws_url) as ws:
            hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
            assert hello["event"] == "connected", hello
            await ws.send("ping")
            pong = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
            assert pong["event"] == "pong", pong
            print(f"WS LIVE OK: connected={hello['data']['rooms']} | pong={pong['data']}")

    # Validate Dockerfile & docker-compose.yml structure
    import yaml
    with open("docker-compose.yml", "r", encoding="utf-8") as f:
        compose = yaml.safe_load(f)
    assert "services" in compose and "app" in compose["services"] and "postgres" in compose["services"]
    with open("Dockerfile", "r", encoding="utf-8") as f:
        df = f.read()
    assert "FROM python:3.13-slim" in df and "HEALTHCHECK" in df and "uvicorn backend.main:app" in df
    print("DOCKER VALIDATION OK: Dockerfile & docker-compose.yml verified.")


if __name__ == "__main__":
    asyncio.run(main())
