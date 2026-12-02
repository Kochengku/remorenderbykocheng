import sys
from pathlib import Path

from starlette.middleware.wsgi import WSGIMiddleware

BASE_DIR = Path(__file__).resolve().parent
MULTIWEB_DIR = BASE_DIR / "multiweb" / "HEROKU_MULTIWEB"

sys.path.insert(0, str(MULTIWEB_DIR))

from web1.app import app as web1
from web2.app import app as web2
from web3.app import app as web3
from web4.app import app as web4

class HostDispatcher:
    def __call__(self, environ, start_response):
        from werkzeug.wrappers import Response

        host = environ.get("HTTP_HOST", "").split(":")[0].lower()

        if host == "remorender.kocheng.biz.id":
            from remorender_site.app import app as dashboard
            with dashboard.app_context():
                return dashboard(environ, start_response)
        apps = {
            "control.kocheng.biz.id": web1,
            "kocheng.biz.id": web2,
            "control.skyforgia.web.id": web3,
            "skyforgia.web.id": web4,
        }
        flask_app = apps.get(host)
        if flask_app:
            with flask_app.app_context():
                return flask_app(environ, start_response)
        return Response("Domain tidak ditemukan", status=404)(
            environ, start_response
        )

flask_gateway = WSGIMiddleware(HostDispatcher())

sys.path.insert(0, str(BASE_DIR / "api"))
from main import app as remotion_app

class MultiWebGateway:
    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await remotion_app(scope, receive, send)
            return

        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            host = headers.get(b"host", b"").decode().split(":")[0].lower()

            if host == "render.kocheng.biz.id":
                await remotion_app(scope, receive, send)
            else:
                await flask_gateway(scope, receive, send)
            return

        await remotion_app(scope, receive, send)

app = MultiWebGateway()
