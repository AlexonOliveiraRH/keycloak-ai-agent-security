"""HTTP requests restricted to the explicitly configured endpoint."""
import os
import urllib.request

# W3C Trace Context / Baggage carried from a parent process (e.g. demo-ui).
# Demo-ui injects these via OpenTelemetry propagation into the child env;
# we forward them as request headers so autoinstrumented backends continue
# the same trace. No OpenTelemetry SDK required in the agents.
_TRACE_ENV_HEADERS = (
    ("TRACEPARENT", "traceparent"),
    ("TRACESTATE", "tracestate"),
    ("BAGGAGE", "baggage"),
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def apply_trace_context(request):
    """Attach W3C propagation headers from the process environment if present."""
    for env_name, header in _TRACE_ENV_HEADERS:
        value = os.environ.get(env_name)
        if not value:
            continue
        # urllib stores headers with Title-Case keys; avoid duplicates.
        if request.has_header(header) or request.has_header(header.title()):
            continue
        request.add_header(header, value)
    return request


def urlopen(request, timeout=30, context=None):
    """Reject redirects, including cross-origin and HTTPS downgrade responses."""
    apply_trace_context(request)
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=context))
    return opener.open(request, timeout=timeout)
