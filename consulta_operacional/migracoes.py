"""Migrações idempotentes da Central de Consulta Operacional.

As tabelas nascem via ``Base.metadata.create_all`` (os modelos são importados
por ``routes`` antes do ``create_all`` no ``main.py``). Este módulo garante, de
forma idempotente, que bancos já existentes também recebam as tabelas e
colunas adicionadas ao módulo.
"""

from __future__ import annotations

import logging

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from consulta_operacional.models import (
    ConsultaDocumento,
    ConsultaDocumentoRevisao,
    ConsultaGuia,
    ConsultaRagTrecho,
    consulta_documento_instalacao,
    consulta_guia_documento,
    consulta_guia_instalacao,
)

LOGGER = logging.getLogger("consulta_operacional.migracoes")

TABELAS = [
    ConsultaDocumento.__table__,
    ConsultaDocumentoRevisao.__table__,
    ConsultaGuia.__table__,
    consulta_documento_instalacao,
    consulta_guia_instalacao,
    consulta_guia_documento,
    ConsultaRagTrecho.__table__,
]


def aplicar_migracoes(db: Session) -> list[str]:
    """Aplica/garante a estrutura do módulo e retorna as ações executadas."""
    acoes: list[str] = []
    bind = db.get_bind()

    # Garante tabelas novas em bancos criados antes do módulo.
    existentes = set(inspect(bind).get_table_names())
    for tabela in TABELAS:
        if tabela.name not in existentes:
            tabela.create(bind=bind, checkfirst=True)
            acoes.append(f"tabela criada: {tabela.name}")

    # Garante colunas adicionadas posteriormente em bancos já migrados.
    colunas_esperadas = {
        "consulta_documento": {
            "tema": "VARCHAR(80) NULL",
            "conteudo_rag": "TEXT NULL",
            "permite_rag": "TINYINT(1) NOT NULL DEFAULT 1",
        },
        "consulta_guia": {
            "tema": "VARCHAR(80) NULL",
            "palavras_chave": "TEXT NULL",
            "referencias_paginas": "TEXT NULL",
        },
        "consulta_rag_trecho": {
            "embedding_json": "TEXT NULL",
            "embedding_modelo": "VARCHAR(40) NULL",
            "pagina_inicio": "INT NULL",
            "pagina_fim": "INT NULL",
        },
    }
    for tabela, colunas in colunas_esperadas.items():
        if not inspect(bind).has_table(tabela):
            continue
        existentes_colunas = {
            coluna["name"] for coluna in inspect(bind).get_columns(tabela)
        }
        for nome, definicao in colunas.items():
            if nome not in existentes_colunas:
                db.execute(
                    text(
                        f"ALTER TABLE {tabela} ADD COLUMN {nome} {definicao}"
                    )
                )
                acoes.append(f"coluna criada: {tabela}.{nome}")
    if acoes:
        db.commit()
        LOGGER.info("Migrações Consulta Operacional aplicadas: %s", ", ".join(acoes))
    return acoes
