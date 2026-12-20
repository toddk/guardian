"""Authenticate dashboard reads while leaving individual mutation credentials under test."""
import httpx
from fastapi import FastAPI

from guardian.enroll import issue


class DashboardTransport(httpx.ASGITransport):
    def __init__(self, app: FastAPI):
        super().__init__(app=app)
        self.session_cookie = ""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.startswith("/api/v1/"):
            if not self.session_cookie:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=self.app), base_url="http://localhost",
                    headers={"Origin": "http://localhost", "X-Guardian-Action": "dashboard"},
                ) as owner:
                    status = (await owner.get("/api/v1/admin/session")).json()
                    data = {"password": "synthetic-owner-password"}
                    if not status["enrolled"]:
                        data["code"] = issue(self.app.state.sessions.engine)
                    action = "enroll" if "code" in data else "login"
                    response = await owner.post("/api/v1/admin/" + action, json=data)
                    response.raise_for_status()
                    self.session_cookie = "guardian_local=" + owner.cookies["guardian_local"]
            request.headers["Cookie"] = self.session_cookie
        return await super().handle_async_request(request)
