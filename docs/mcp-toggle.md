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

# The MCP on/off switch (per site)

The MCP section (the AI-connect box on the landing page, the
`/mcp-guide` page, the `/mcp` endpoint and the sitemap entry) is a
per-site switch that lives in Directus, not in an env var. The
switch is `site_settings.mcp_enabled` (boolean). The logic stays in
this code; Directus only holds the switch — the same pattern as
`sells_used`.

## The switch

| `mcp_enabled` in Directus | What the visitor sees |
| --- | --- |
| `true` | Everything works (the default) |
| `false` | No MCP box, `/mcp-guide` 404, `/mcp` 404, sitemap drops `/mcp-guide` |
| missing / `NULL` | On (default). Existing sites keep working until the field exists and is switched off. |

## How it works

- `integrations/directus_client.py` — `SiteSettings` gains
  `mcp_enabled: bool`; the fetch list gains the field; the mapping
  is `row.get("mcp_enabled") is not False` (only an explicit `False`
  turns it off); the fallback has `mcp_enabled: True`.
- `templates/landing.html` — the MCP promo box is wrapped in
  `{% if site.settings.mcp_enabled %}`. The Instagram box is
  untouched and always shows.
- `api/routes/pages.py` — `mcp_guide_page` raises 404 when the
  switch is off; `sitemap_xml` is now async and lists `/mcp-guide`
  only when the switch is on.
- `integrations/mcp_server.py` — `MCPAuthMiddleware` checks the
  switch (via the cached site content) before the auth check. When
  off it answers `404 {"detail": "MCP is disabled on this site"}` and
  the SDK app never runs. Any failure (no HTTP client yet, Directus
  down, cache error) fails OPEN — MCP stays on, so a CMS outage never
  kills MCP.

## Switching a site off (or on)

In the Directus panel of that site, open `site_settings` row 1 and
set `mcp_enabled` to `false` (or `true`). No code change, no deploy,
no restart. The site content is cached for 60 seconds, so the change
shows within a minute (or flush the Redis `bandeh:site:content` key
for an instant switch).

## Tests

`tests/check_mcp_toggle.py` — three scenarios against a mocked
Directus: on (box shown, guide 200, `/mcp` live, sitemap lists it),
off (box hidden, guide 404, `/mcp` 404, sitemap drops it), and
field absent (default on).
