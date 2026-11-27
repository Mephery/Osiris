# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""application : source Linux (depot d'editeur, .deb, snap, premiere connexion)
domain_config.linux_docker_group : groupe AD qui a acces a Docker

Le catalogue ne savait poser que des paquets des depots Ubuntu : la liste des
logiciels des postes (navigateurs, editeurs, Docker...) vient en grande partie
de depots d'editeurs ou de snaps.

Revision ID: 0051
Revises: 0050
Create Date: 2026-11-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0051"
down_revision: Union[str, None] = "0050"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLONNES = [
    ("application", "linux_source", "VARCHAR NOT NULL DEFAULT 'apt'"),
    ("application", "linux_repo", "VARCHAR NOT NULL DEFAULT ''"),
    ("application", "linux_repo_key", "VARCHAR NOT NULL DEFAULT ''"),
    ("application", "snap_classic", "BOOLEAN NOT NULL DEFAULT FALSE"),
    ("application", "linux_user_script", "VARCHAR NOT NULL DEFAULT ''"),
    ("domain_config", "linux_docker_group", "VARCHAR NOT NULL DEFAULT ''"),
]


def upgrade() -> None:
    bind = op.get_bind()
    for table, col, ddl in _COLONNES:
        bind.execute(sa.text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {ddl}"))


def downgrade() -> None:
    for table, col, _ in reversed(_COLONNES):
        op.drop_column(table, col)
