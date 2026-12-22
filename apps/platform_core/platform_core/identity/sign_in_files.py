# SPDX-License-Identifier: MIT
"""White label B4 (AJA-5417): the tenant sign-in page loads its files from a neutral address.

The framework serves app files under `/assets/<app folder>/`, so the address names the app folder.
This `page_renderer` hook serves the sign-in page files and their fonts under `/sign-in/` instead. Custom
renderers run before the built-in ones (frappe/website/path_resolver.py, `PathResolver.resolve`).
The built-in static renderer refuses `.css` and `.js` files (`UNSUPPORTED_STATIC_PAGE_TYPES` in
frappe/website/page_renderers/static_page.py), so no other renderer answers these paths.

Only the fixed routes below are served. The route never becomes a file path, so a request cannot
reach another file. The strict page policy allows only same-origin files (`shell/headers.py`).
"""

from pathlib import Path

from werkzeug.wrappers import Response

# Public route -> file inside the app package.
FILES = {
	"sign-in/style.css": "public/identity/login.css",
	"sign-in/script.js": "public/identity/login.js",
	# The page and the panel share one font folder (design/shared/README.md).
	"sign-in/fonts/outfit-latin.woff2": "public/panel/fonts/outfit-latin-wght-normal.woff2",
	"sign-in/fonts/outfit-latin-ext.woff2": "public/panel/fonts/outfit-latin-ext-wght-normal.woff2",
}
MEDIA_TYPES = {".css": "text/css", ".js": "text/javascript", ".woff2": "font/woff2"}
# The file changes only with a release. A short cache keeps a release visible soon.
CACHE_CONTROL = "public, max-age=3600"
APP_ROOT = Path(__file__).resolve().parents[1]


class SignInFiles:
	"""A `page_renderer` hook class: `can_render` picks the route, `render` answers with the file."""

	def __init__(self, path: str, http_status_code: int | None = None):
		self.path = (path or "").strip("/ ")
		self.http_status_code = http_status_code or 200

	def can_render(self) -> bool:
		return self.path in FILES

	def render(self) -> Response:
		source = APP_ROOT / FILES[self.path]
		response = Response(source.read_bytes(), status=200)
		response.mimetype = MEDIA_TYPES[source.suffix]
		response.headers["Cache-Control"] = CACHE_CONTROL
		return response

