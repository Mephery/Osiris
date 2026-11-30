# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""organization.teamviewer_assignment : ID d'affectation TeamViewer du client
application TeamViewer : installable sous Linux (paquet .deb de l'editeur)

Les postes etaient ajoutes a la main au compte TeamViewer, avec un mot de passe
« nom du PC + suffixe commun ». L'ID d'affectation, cree dans la console de
l'organisation, range le poste dans le bon groupe sans mot de passe. Un ID par
client : il est porte par l'organisation, chiffre comme la cle WithSecure.

Cote Linux, TeamViewer n'etait pose que si le profil avait un suffixe de mot de
passe. Il devient une case du catalogue, comme sous Windows.

Revision ID: 0052
Revises: 0051
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0052"
down_revision: Union[str, None] = "0051"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TV_DEB = "https://download.teamviewer.com/download/linux/teamviewer-host_amd64.deb"


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text(
        "ALTER TABLE organization ADD COLUMN IF NOT EXISTS teamviewer_assignment "
        "VARCHAR NOT NULL DEFAULT ''"))
    # Seulement si personne n'a deja renseigne la partie Linux a la main.
    bind.execute(sa.text(
        "UPDATE application SET apt_package = 'teamviewer-host', linux_source = 'deb', "
        "linux_repo = :deb WHERE winget_id = 'TeamViewer.TeamViewer' AND apt_package = ''"),
        {"deb": TV_DEB})


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("ALTER TABLE organization DROP COLUMN IF EXISTS teamviewer_assignment"))
    bind.execute(sa.text(
        "UPDATE application SET apt_package = '', linux_source = 'apt', linux_repo = '' "
        "WHERE winget_id = 'TeamViewer.TeamViewer' AND linux_repo = :deb"), {"deb": TV_DEB})
