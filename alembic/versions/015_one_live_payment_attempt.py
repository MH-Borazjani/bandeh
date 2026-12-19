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
"""015: one live payment attempt per order (partial unique index).

``start_payment`` now locks the order row so two concurrent starts
cannot both create an attempt. This index is the database-level
backstop: at most one row per order may be in ``created`` or
``waiting`` at any moment.
"""

import sqlalchemy as sa
from alembic import op

revision: str = "015_one_live_payment_attempt"
down_revision: str | None = "014_remove_product_model"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Heal any duplicate live attempts left by the old race before the
    # unique index is created: keep the newest live try per order and
    # mark the older ones expired.
    op.execute(
        sa.text(
            """
            UPDATE payment_attempts
            SET status = 'expired'
            WHERE status IN ('created', 'waiting')
              AND id NOT IN (
                  SELECT id FROM (
                      SELECT id,
                             ROW_NUMBER() OVER (
                                 PARTITION BY order_id
                                 ORDER BY created_at DESC, id DESC
                             ) AS rn
                      FROM payment_attempts
                      WHERE status IN ('created', 'waiting')
                  ) ranked
                  WHERE rn = 1
              )
            """
        )
    )
    op.create_index(
        "uq_payment_attempts_one_live_per_order",
        "payment_attempts",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('created', 'waiting')"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_payment_attempts_one_live_per_order",
        table_name="payment_attempts",
    )
