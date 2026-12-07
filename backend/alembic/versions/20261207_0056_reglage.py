# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""reglage : réglages du serveur saisis dans l'interface (priment sur le .env)

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0056"
down_revision: Union[str, None] = "0055"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(sa.text("""
        CREATE TABLE IF NOT EXISTS reglage (
            cle VARCHAR PRIMARY KEY,
            valeur VARCHAR NOT NULL DEFAULT '',
            modifie_le TIMESTAMPTZ NOT NULL DEFAULT now(),
            modifie_par VARCHAR NOT NULL DEFAULT ''
        )
    """))


def downgrade() -> None:
    op.get_bind().execute(sa.text("DROP TABLE IF EXISTS reglage"))
