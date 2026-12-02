# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""organization.glpi_tag : étiquette GLPI du client

L'agent GLPI, posé d'office sur chaque poste, envoie cette étiquette avec son
inventaire ; GLPI range la machine dans l'entité qui porte la même étiquette
(une seule règle d'affectation pour tous les clients).

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0054"
down_revision: Union[str, None] = "0053"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(sa.text(
        "ALTER TABLE organization ADD COLUMN IF NOT EXISTS glpi_tag VARCHAR NOT NULL DEFAULT ''"))


def downgrade() -> None:
    op.get_bind().execute(sa.text("ALTER TABLE organization DROP COLUMN IF EXISTS glpi_tag"))
