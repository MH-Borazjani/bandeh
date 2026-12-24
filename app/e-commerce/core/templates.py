# Copyright (C) 2026 Mohammadhossein Borazjani
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""Template rendering configuration for Jinja2."""

from pathlib import Path
from typing import Any, cast

from fastapi.templating import Jinja2Templates

# Path to the templates directory (app/e-commerce/templates)
TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

templates = Jinja2Templates(directory=TEMPLATES_DIR)

_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def to_persian_digits(value: object) -> str:
    """Convert ASCII digits to Persian digits."""
    if value is None:
        return ""
    return str(value).translate(_FA_DIGITS)


def to_persian_item_count(value: object) -> str:
    """Format an item count in Persian digits followed by 'کالا' (e.g. '۱ کالا')."""
    if value is None:
        return "۰ کالا"
    return f"{str(value).translate(_FA_DIGITS)} کالا"


def to_compact_price(value: int | str | None) -> dict[str, str]:
    """Compact price for product displays: 32,000,000 -> {'value': '۳۲', 'unit': 'میلیون'}.

    28,500,000 -> {'value': '۲۸٫۵', 'unit': 'میلیون'}; 500,000 -> '۵۰۰ هزار'.
    Display only: cart totals, checkout, orders and payment pages keep the
    exact full amount, because that is the money that moves.
    """
    if value is None:
        return {"value": "", "unit": ""}
    try:
        amount = int(value)
    except (TypeError, ValueError):
        return {"value": "", "unit": ""}
    if amount >= 1_000_000:
        text = f"{amount / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return {"value": text.translate(_FA_DIGITS).replace(".", "٫"), "unit": "میلیون"}
    if amount >= 1_000:
        text = f"{amount / 1_000:.1f}".rstrip("0").rstrip(".")
        return {"value": text.translate(_FA_DIGITS).replace(".", "٫"), "unit": "هزار"}
    return {"value": str(amount).translate(_FA_DIGITS), "unit": ""}


templates.env.filters["persian_digits"] = to_persian_digits
templates.env.filters["item_count"] = to_persian_item_count
templates.env.filters["compact_price"] = to_compact_price

cast(dict[str, Any], templates.env.globals)["base_template"] = "base.html"

# Cache-bust the stylesheet: browsers kept the old tailwind.css after a
# redesign, so new template classes rendered unstyled. The version is the
# file's mtime, so every CSS change produces a fresh URL automatically.
_CSS_FILE = TEMPLATES_DIR.parent / "static" / "css" / "tailwind.css"
try:
    _css_version = str(int(_CSS_FILE.stat().st_mtime))
except OSError:
    _css_version = "0"
cast(dict[str, Any], templates.env.globals)["css_version"] = _css_version


def _htmx_context_processor(request: object) -> dict[str, object]:
    """Provide HTMX layout flags and dynamic base template."""
    is_htmx = False
    if hasattr(request, "headers"):
        headers = getattr(request, "headers", {})
        is_htmx = (
            headers.get("hx-request") == "true"
            or headers.get("HX-Request") == "true"
        )
    return {
        "is_htmx": is_htmx,
        "base_template": "base_fragment.html" if is_htmx else "base.html",
    }


def _site_context_processor(request: object) -> dict[str, object]:
    """Provide the CMS site content as ``site`` in every template.

    The middleware fills ``request.state.site`` (cached, with a
    hardcoded fallback). When the middleware did not run — a template
    rendered outside a page request — fall back the same way, so the
    header and footer always have something to show.
    """
    site: object = None
    state = getattr(request, "state", None)
    if state is not None:
        site = getattr(state, "site", None)
    if not isinstance(site, dict):
        from integrations.directus_client import FALLBACK_SITE_CONTENT

        site = FALLBACK_SITE_CONTENT
    return {"site": site}


def _csrf_context_processor(request: object) -> dict[str, object]:
    """Provide ``csrf_token`` for hidden fields in plain POST forms.

    The CSRF middleware mints/validates the token and stores it on
    ``request.state`` before the route renders, so the form field and
    the response cookie always carry the same value.
    """
    state = getattr(request, "state", None)
    token = getattr(state, "csrf_token", None) if state is not None else None
    if not isinstance(token, str):
        cookies = getattr(request, "cookies", {})
        token = cookies.get("bandeh_csrf", "") if hasattr(cookies, "get") else ""
    return {"csrf_token": token}


templates.context_processors.append(_htmx_context_processor)
templates.context_processors.append(_site_context_processor)
templates.context_processors.append(_csrf_context_processor)

__all__ = [
    "TEMPLATES_DIR",
    "templates",
    "to_persian_digits",
    "to_persian_item_count",
    "to_compact_price",
]


