from pathlib import Path

import httpx
import pytest

from app.main import app

ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = ROOT / "app" / "web"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_frontend_home_page_is_served() -> None:
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert 'lang="zh-CN"' in response.text
    for element_id in (
        "ticket-form",
        "message",
        "actor-id",
        "ticket-result",
        "approval-section",
        "approval-form",
    ):
        assert f'id="{element_id}"' in response.text


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/ui/styles.css", "text/css"),
        ("/ui/app.js", "javascript"),
    ],
)
async def test_frontend_assets_are_served(path: str, content_type: str) -> None:
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(path)

    assert response.status_code == 200
    assert content_type in response.headers["content-type"]
    assert response.text.strip()


def test_frontend_uses_existing_ticket_api_and_session_scoped_approval_token() -> None:
    script = (WEB_ROOT / "app.js").read_text(encoding="utf-8")

    for endpoint in (
        '"/api/tickets"',
        "`/api/tickets/${encodeURIComponent(ticketId)}`",
        "`/api/tickets/${encodeURIComponent(ticketId)}/approval`",
    ):
        assert endpoint in script
    assert "X-Approver-Token" in script
    assert "sessionStorage" in script
    assert "localStorage" not in script


def test_frontend_is_self_contained() -> None:
    html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
    css = (WEB_ROOT / "styles.css").read_text(encoding="utf-8")

    for asset in (html, css):
        assert "https://" not in asset
        assert "http://" not in asset
    assert 'src="/ui/app.js"' in html
    assert 'href="/ui/styles.css"' in html
