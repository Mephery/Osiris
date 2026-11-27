# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""domain_config.linux_sudo_group : groupe AD qui recoit sudo sur les postes Linux

Sur un poste Linux joint au domaine, seul ce groupe obtient sudo (avec mot de
passe). Vide = personne du domaine n'a sudo ; seul l'administrateur local
(mot de passe garde par OSIRIS) l'a.

Revision ID: 0050
Revises: 0049
Create Date: 2026-11-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0050"
down_revision: Union[str, None] = "0049"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(sa.text(
        "ALTER TABLE domain_config ADD COLUMN IF NOT EXISTS linux_sudo_group "
        "VARCHAR NOT NULL DEFAULT ''"))


def downgrade() -> None:
    op.drop_column("domain_config", "linux_sudo_group")
