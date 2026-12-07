from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles


class SPAStaticFiles(StaticFiles):
    """Serve built assets and fall back to index.html for React routes."""

    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            response = None
        if response is None:
            # A browser navigating to a client-side route expects the shell
            # even when the route contains a dot; an asset request does not.
            if Path(path).suffix and not self._accepts_html(scope):
                raise HTTPException(status_code=404)
            return await super().get_response('index.html', scope)
        if response.status_code != 404 or Path(path).suffix:
            return response
        return await super().get_response('index.html', scope)

    @staticmethod
    def _accepts_html(scope) -> bool:
        headers = dict(scope.get('headers', []))
        return b'text/html' in headers.get(b'accept', b'')
