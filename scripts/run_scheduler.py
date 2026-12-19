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
"""Dedicated background scheduler process for production.

Runs the three periodic timers once per deployment (not once per web
worker): reservation-expiry cleanup, failed-payment reminders and the
Meilisearch index sync. The web process leaves these timers off when
``ENVIRONMENT=production`` (or ``BANDEH_INPROCESS_SCHEDULER=0``).

Run it from the repository root (or in the scheduler container):

    uv run python scripts/run_scheduler.py
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "app" / "e-commerce"
for _path in (REPO_ROOT, APP_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from db.session import get_engine  # noqa: E402
from services.scheduler import (  # noqa: E402
    FailedPaymentReminderTask,
    ReservationCleanupTask,
    SearchIndexTask,
)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    logger = logging.getLogger("bandeh.scheduler")
    cleanup = ReservationCleanupTask(interval_seconds=60.0)
    reminders = FailedPaymentReminderTask(interval_seconds=60.0)
    search = SearchIndexTask(interval_seconds=300.0)
    tasks = [cleanup, reminders, search]
    for task in tasks:
        task.start()
    logger.info("Scheduler process started")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover - non-POSIX
            pass

    await stop.wait()
    logger.info("Scheduler process stopping")
    for task in reversed(tasks):
        await task.stop()
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
