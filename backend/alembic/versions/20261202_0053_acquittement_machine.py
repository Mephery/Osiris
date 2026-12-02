# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""machine.acquitte_* : acquittement d'un souci « À traiter »

Un souci réglé à la main (logiciel installé, test qui échoue pour une raison
connue) restait « à traiter » pour toujours : OSIRIS ne pouvait pas voir qu'on
s'en était occupé. L'opérateur acquitte désormais UNE raison précise ; elle
revient si la raison change ou si la machine est redéployée.

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0053"
down_revision: Union[str, None] = "0052"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    for col in ("acquitte_raison", "acquitte_note", "acquitte_par"):
        bind.execute(sa.text(
            f"ALTER TABLE machine ADD COLUMN IF NOT EXISTS {col} VARCHAR NOT NULL DEFAULT ''"))
    bind.execute(sa.text(
        "ALTER TABLE machine ADD COLUMN IF NOT EXISTS acquitte_le TIMESTAMP WITHOUT TIME ZONE"))


def downgrade() -> None:
    bind = op.get_bind()
    for col in ("acquitte_raison", "acquitte_note", "acquitte_par", "acquitte_le"):
        bind.execute(sa.text(f"ALTER TABLE machine DROP COLUMN IF EXISTS {col}"))
