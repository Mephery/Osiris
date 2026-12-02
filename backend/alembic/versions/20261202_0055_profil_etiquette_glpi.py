# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""profile.glpi_tag : étiquette GLPI propre à un profil

Remplace celle de l'organisation quand elle est définie : un même domaine (donc
une même organisation OSIRIS) peut couvrir deux entités GLPI, une par profil.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0055"
down_revision: Union[str, None] = "0054"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(sa.text(
        "ALTER TABLE profile ADD COLUMN IF NOT EXISTS glpi_tag VARCHAR NOT NULL DEFAULT ''"))


def downgrade() -> None:
    op.get_bind().execute(sa.text("ALTER TABLE profile DROP COLUMN IF EXISTS glpi_tag"))
