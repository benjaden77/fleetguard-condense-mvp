"""Serve the same dashboard under a root or a configured ingress path."""

import mimetypes
import re
from urllib.parse import unquote, urlsplit


_SEGMENT = re.compile(r"[A-Za-z0-9_.~-]+")
_CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}


def public_base_path(value):
    """Return an empty root prefix or a safe absolute path without its trailing slash."""
    value = value.strip()
    if value in {"", "/"}:
        return ""
    parts = value.removesuffix("/").split("/")
    if parts[0] or any(part in {".", ".."} or not _SEGMENT.fullmatch(part) for part in parts[1:]):
        raise ValueError("FLEET_PUBLIC_BASE_PATH must be an absolute path of safe URL segments.")
    return "/".join(parts)


def mounted_target(request_target, prefix):
    """Resolve a retained or proxy-stripped URL to an application request."""
    target = urlsplit(request_target)
    if target.scheme or target.netloc or target.fragment or not target.path.startswith("/"):
        raise ValueError("Use an application-relative request path.")
    if prefix and target.path == prefix:
        redirect = prefix + "/" + ("?" + target.query if target.query else "")
        return target._replace(path="/"), redirect
    if prefix and target.path.startswith(prefix + "/"):
        return target._replace(path=target.path[len(prefix):]), None
    return target, None


def public_asset(public, request_path, prefix):
    """Resolve and load an asset contained in the dashboard's public directory."""
    public = public.resolve()
    path = unquote(request_path, errors="strict")
    relative = "index.html" if path == "/" else path.removeprefix("/")
    file_path = (public / relative).resolve()
    if not file_path.is_relative_to(public):
        raise PermissionError("Asset path leaves the public directory.")
    if not file_path.is_file():
        return None
    suffix = file_path.suffix.lower()
    content_type = _CONTENT_TYPES.get(suffix) or mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
    content = file_path.read_bytes()
    if prefix and file_path == public / "index.html":
        base = f'<base href="{prefix}/">'.encode("ascii")
        content = content.replace(b"<head>", b"<head>\n  " + base, 1)
    return content, content_type
