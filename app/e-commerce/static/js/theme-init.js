/*
 * Copyright (C) 2026 Mohammadhossein Borazjani
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program.  If not, see <https://www.gnu.org/licenses/>.
 */
  /* Apply saved theme before first paint (no flash). Dark is default. */
  try {
    var __bandehTheme = window.localStorage.getItem("bandeh-theme");
    if (__bandehTheme === "light") {
      document.documentElement.setAttribute("data-theme", "light");
      document.documentElement.classList.remove("dark");
    } else if (__bandehTheme === "warm") {
      document.documentElement.setAttribute("data-theme", "warm");
      document.documentElement.classList.add("dark");
    } else {
      document.documentElement.setAttribute("data-theme", "dark");
      document.documentElement.classList.add("dark");
    }
  } catch (e) { /* storage unavailable: stay dark */ }
