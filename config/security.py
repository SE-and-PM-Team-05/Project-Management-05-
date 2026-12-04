"""Security headers Django doesn't set on its own (REQ-SEC-008, docs/security/owasp-top-10.md).

Django's SecurityMiddleware already sends HSTS, X-Content-Type-Options, Referrer-Policy and
Cross-Origin-Opener-Policy, and XFrameOptionsMiddleware sends X-Frame-Options: DENY (config/settings.py).
"""

from urllib.parse import urlparse

from django.conf import settings


def content_security_policy():
    """Scripts only from our own files (static/js/app.js), so an injected <script> or onclick="…" doesn't run.

    Inline styles stay allowed: the templates use <style> blocks and style="…", and CSS can't run code. Forms may
    also go to Keycloak, because logging out posts to us and we redirect to Keycloak's logout page, which browsers
    check against form-action too.
    """
    keycloak = urlparse(settings.KEYCLOAK_REALM_URL)
    keycloak_origin = f"{keycloak.scheme}://{keycloak.netloc}"
    return "; ".join(
        [
            "default-src 'self'",
            "script-src 'self'",
            "style-src 'self' 'unsafe-inline'",
            "img-src 'self' data:",
            "object-src 'none'",
            "base-uri 'self'",
            f"form-action 'self' {keycloak_origin}",
            "frame-ancestors 'none'",
        ]
    )


PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.csp = content_security_policy()

    def __call__(self, request):
        response = self.get_response(request)
        response.headers.setdefault("Content-Security-Policy", self.csp)
        response.headers.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        return response
