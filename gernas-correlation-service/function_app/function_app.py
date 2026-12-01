"""Azure Functions entry: the same WSGI application, behind App Service Authentication (CS_AUTH_MODE=easyauth)."""
import azure.functions as func

from correlation_service.app import build


def _let_5xx_through():
    """Make the Functions WSGI adapter pass our 5xx answers on to the caller.

    By default azure-functions turns every WSGI answer with status >= 500 into an exception, so the host answers a bare
    500 and the caller never sees our 503 store_unavailable (or /readyz 503). This keeps only its check of the WSGI error
    stream. If the adapter's internals change, nothing is patched and the default behaviour stays.
    """
    try:
        from azure.functions import _http_wsgi
        original = _http_wsgi.WsgiMiddleware._handle_errors
    except (ImportError, AttributeError):
        return

    def handle_errors(self, wsgi_response):
        """Raise only when the application wrote to the WSGI error stream; a 5xx status alone is a normal answer."""
        if self._wsgi_error_buffer.tell() > 0:
            original(self, wsgi_response)

    _http_wsgi.WsgiMiddleware._handle_errors = handle_errors


_let_5xx_through()

app = func.WsgiFunctionApp(app=build(), http_auth_level=func.AuthLevel.ANONYMOUS)
