"""Fixed model catalogue and the private Worker -> API transport. No provider credentials here."""

import httpx
from app.ports.model_gateway import ModelRequest, ModelResponse, ModelUnavailable

PRESETS = {
    "deepseek": ("https://api.deepseek.com", "deepseek-flash"),
    "openai": ("https://api.openai.com/v1", "gpt-5.4-mini"),
    "qwen": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
}


class PersonalGateway:
    def __init__(self, settings):
        self.client = httpx.AsyncClient(
            base_url=settings.byok_internal_url,
            trust_env=False,
            follow_redirects=False,
            headers={
                "X-Campus-Service": settings.byok_service_token.get_secret_value()
            },
            timeout=settings.llm_timeout_seconds + 2,
        )

    async def available(self, run_id):
        try:
            response = await self.client.post(
                "/_internal/available", json={"run": run_id}
            )
            return response.status_code == 204
        except httpx.HTTPError:
            return False

    async def generate_reserved(
        self, request: ModelRequest, call_id: str
    ) -> ModelResponse:
        if not call_id:
            raise ModelUnavailable("missing reservation", retryable=False)
        try:
            response = await self.client.post(
                "/_internal/generate",
                json={
                    "call": call_id,
                    "request": request.model_dump(mode="json"),
                },
            )
            if response.status_code != 200:
                raise ModelUnavailable(
                    "personal gateway unavailable",
                    retryable=response.status_code == 503,
                    error_code="personal_unavailable",
                )
            return ModelResponse.model_validate(response.json())
        except (ValueError, httpx.HTTPError) as exc:
            raise ModelUnavailable(
                "personal gateway failure",
                retryable=False,
                error_code="personal_unavailable",
            ) from exc
