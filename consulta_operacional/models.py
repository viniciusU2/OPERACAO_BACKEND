"""Modelos da Central de Consulta Operacional.

Tabelas novas, integradas ao Base/SQLAlchemy já existente do ENGVI e
relacionadas às instalações cadastradas em `subestacao`.
"""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import relationship

from database import Base

# Texto integral de PDFs e trechos de RAG podem passar do limite de 64 KB do
# TEXT do MySQL; usa LONGTEXT no MySQL e TEXT nos demais bancos (testes).
TEXTO_LONGO = Text().with_variant(LONGTEXT, "mysql")

consulta_documento_instalacao = Table(
    "consulta_documento_instalacao",
    Base.metadata,
    Column(
        "id_documento",
        Integer,
        ForeignKey("consulta_documento.id_documento", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "id_subestacao",
        Integer,
        ForeignKey("subestacao.id_subestacao", ondelete="CASCADE"),
        primary_key=True,
    ),
)

consulta_guia_instalacao = Table(
    "consulta_guia_instalacao",
    Base.metadata,
    Column(
        "id_guia",
        Integer,
        ForeignKey("consulta_guia.id_guia", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "id_subestacao",
        Integer,
        ForeignKey("subestacao.id_subestacao", ondelete="CASCADE"),
        primary_key=True,
    ),
)

consulta_guia_documento = Table(
    "consulta_guia_documento",
    Base.metadata,
    Column(
        "id_guia",
        Integer,
        ForeignKey("consulta_guia.id_guia", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "id_documento",
        Integer,
        ForeignKey("consulta_documento.id_documento", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class ConsultaDocumento(Base):
    __tablename__ = "consulta_documento"
    __table_args__ = (
        UniqueConstraint("codigo", name="uq_consulta_documento_codigo"),
        Index("ix_consulta_documento_filtros", "categoria", "tema", "status", "situacao"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id_documento = Column(Integer, primary_key=True, autoincrement=True)

    codigo = Column(String(120), nullable=False, index=True)
    titulo = Column(String(255), nullable=False)
    categoria = Column(String(80), nullable=False, index=True)
    orgao_emissor = Column(String(150), nullable=True)
    revisao = Column(String(30), nullable=True)
    data_publicacao = Column(Date, nullable=True)
    vigencia_inicio = Column(Date, nullable=True)
    vigencia_fim = Column(Date, nullable=True)
    situacao = Column(String(30), nullable=False, default="VIGENTE", index=True)
    status = Column(String(30), nullable=False, default="RASCUNHO", index=True)
    tema = Column(String(80), nullable=True, index=True)

    descricao = Column(TEXTO_LONGO, nullable=True)
    palavras_chave = Column(Text, nullable=True)
    url_externa = Column(String(600), nullable=True)

    arquivo_nome_original = Column(String(255), nullable=True)
    arquivo_nome_armazenado = Column(String(255), nullable=True)
    arquivo_caminho = Column(String(600), nullable=True)
    arquivo_tamanho = Column(Integer, nullable=True)
    arquivo_mime = Column(String(100), nullable=True)

    # Texto base para geração de trechos e futura indexação vetorial/RAG.
    conteudo_rag = Column(TEXTO_LONGO, nullable=True)
    permite_rag = Column(Boolean, nullable=False, default=True)

    criado_por = Column(Integer, ForeignKey("usuarios.id", ondelete="SET NULL"), nullable=True)
    atualizado_por = Column(Integer, ForeignKey("usuarios.id", ondelete="SET NULL"), nullable=True)
    aprovado_por = Column(Integer, ForeignKey("usuarios.id", ondelete="SET NULL"), nullable=True)
    aprovado_em = Column(DateTime, nullable=True)

    criado_em = Column(DateTime, nullable=False, default=datetime.utcnow)
    atualizado_em = Column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    instalacoes = relationship(
        "Subestacao",
        secondary=consulta_documento_instalacao,
        lazy="selectin",
    )
    revisoes = relationship(
        "ConsultaDocumentoRevisao",
        back_populates="documento",
        cascade="all, delete-orphan",
        order_by="desc(ConsultaDocumentoRevisao.id_revisao)",
    )


class ConsultaDocumentoRevisao(Base):
    __tablename__ = "consulta_documento_revisao"
    __table_args__ = (
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id_revisao = Column(Integer, primary_key=True, autoincrement=True)
    id_documento = Column(
        Integer,
        ForeignKey("consulta_documento.id_documento", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    acao = Column(String(40), nullable=False, default="EDICAO")
    observacao = Column(String(500), nullable=True)
    revisao = Column(String(30), nullable=True)
    titulo = Column(String(255), nullable=True)
    categoria = Column(String(80), nullable=True)
    orgao_emissor = Column(String(150), nullable=True)
    data_publicacao = Column(Date, nullable=True)
    vigencia_inicio = Column(Date, nullable=True)
    vigencia_fim = Column(Date, nullable=True)
    situacao = Column(String(30), nullable=True)
    status = Column(String(30), nullable=True)
    tema = Column(String(80), nullable=True)
    descricao = Column(TEXTO_LONGO, nullable=True)
    palavras_chave = Column(Text, nullable=True)
    url_externa = Column(String(600), nullable=True)
    arquivo_nome_original = Column(String(255), nullable=True)
    snapshot_json = Column(TEXTO_LONGO, nullable=True)

    alterado_por = Column(Integer, ForeignKey("usuarios.id", ondelete="SET NULL"), nullable=True)
    criado_em = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    documento = relationship("ConsultaDocumento", back_populates="revisoes")


class ConsultaGuia(Base):
    __tablename__ = "consulta_guia"
    __table_args__ = (
        Index("ix_consulta_guia_filtros", "tema", "status"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id_guia = Column(Integer, primary_key=True, autoincrement=True)
    titulo = Column(String(255), nullable=False)
    tema = Column(String(80), nullable=True, index=True)
    descricao = Column(TEXTO_LONGO, nullable=False)
    situacao_operacional = Column(TEXTO_LONGO, nullable=True)
    informacoes_principais = Column(TEXTO_LONGO, nullable=True)
    referencias_paginas = Column(TEXTO_LONGO, nullable=True)
    restricoes_observacoes = Column(TEXTO_LONGO, nullable=True)
    link_documento_oficial = Column(String(600), nullable=True)
    palavras_chave = Column(Text, nullable=True)
    status = Column(String(30), nullable=False, default="RASCUNHO", index=True)

    criado_por = Column(Integer, ForeignKey("usuarios.id", ondelete="SET NULL"), nullable=True)
    atualizado_por = Column(Integer, ForeignKey("usuarios.id", ondelete="SET NULL"), nullable=True)
    aprovado_por = Column(Integer, ForeignKey("usuarios.id", ondelete="SET NULL"), nullable=True)
    aprovado_em = Column(DateTime, nullable=True)

    criado_em = Column(DateTime, nullable=False, default=datetime.utcnow)
    atualizado_em = Column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    instalacoes = relationship(
        "Subestacao",
        secondary=consulta_guia_instalacao,
        lazy="selectin",
    )
    documentos_referencia = relationship(
        "ConsultaDocumento",
        secondary=consulta_guia_documento,
        lazy="selectin",
    )


class ConsultaRagTrecho(Base):
    """Trechos indexáveis de documentos/guias.

    Cada trecho guarda origem, referência, páginas inicial/final e conteúdo,
    além do vetor de embedding local (``embedding_json``) e o nome do modelo
    usado (``embedding_modelo``) para a busca híbrida.
    """

    __tablename__ = "consulta_rag_trecho"
    __table_args__ = (
        Index("ix_consulta_rag_origem", "origem_tipo", "origem_id"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id_trecho = Column(Integer, primary_key=True, autoincrement=True)
    origem_tipo = Column(String(20), nullable=False)  # DOCUMENTO | GUIA
    origem_id = Column(Integer, nullable=False)
    ordem = Column(Integer, nullable=False, default=0)
    referencia = Column(String(255), nullable=True)
    titulo = Column(String(255), nullable=True)
    pagina_inicio = Column(Integer, nullable=True)
    pagina_fim = Column(Integer, nullable=True)
    conteudo = Column(TEXTO_LONGO, nullable=False)
    embedding_json = Column(Text, nullable=True)
    embedding_modelo = Column(String(40), nullable=True)
    criado_em = Column(DateTime, nullable=False, default=datetime.utcnow)
