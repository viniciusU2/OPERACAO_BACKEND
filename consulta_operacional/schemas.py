"""Schemas Pydantic da Central de Consulta Operacional."""

from datetime import date, datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


class CategoriaOption(BaseModel):
    key: str
    label: str


class TemaOption(BaseModel):
    key: str
    label: str
    descricao: str


class RagInfo(BaseModel):
    habilitado: bool = False
    modo: str = "preparacao"
    descricao: str = (
        "Pesquisa inteligente sobre trechos de documentos publicados e guias aprovados, "
        "com busca híbrida (lexical + semântica) e referências verificáveis. "
        "Não há geração de texto por IA; o conteúdo não substitui as instruções oficiais "
        "nem autoriza manobras."
    )


class OpcoesResponse(BaseModel):
    categorias: list[CategoriaOption]
    temas: list[TemaOption]
    situacoes: list[CategoriaOption]
    status_documento: list[CategoriaOption]
    status_guia: list[CategoriaOption]
    rag: RagInfo


class InstalacaoRef(BaseModel):
    id_subestacao: int
    nome: str
    tipo_instalacao: Optional[str] = None
    tensao_kv: Optional[float] = None


class DocumentoResponse(BaseModel):
    id_documento: int
    codigo: str
    titulo: str
    categoria: str
    categoria_label: str
    orgao_emissor: Optional[str] = None
    revisao: Optional[str] = None
    data_publicacao: Optional[date] = None
    vigencia_inicio: Optional[date] = None
    vigencia_fim: Optional[date] = None
    situacao: str
    situacao_label: str
    status: str
    status_label: str
    tema: Optional[str] = None
    tema_label: Optional[str] = None
    descricao: Optional[str] = None
    palavras_chave: list[str] = Field(default_factory=list)
    url_externa: Optional[str] = None
    arquivo_nome_original: Optional[str] = None
    arquivo_tamanho: Optional[int] = None
    tem_arquivo: bool = False
    tem_url: bool = False
    tem_conteudo_rag: bool = False
    # Preenchido apenas na consulta detalhada (evita trafegar textos longos em listas).
    conteudo_rag: Optional[str] = None
    permite_rag: bool = True
    instalacoes: list[InstalacaoRef] = Field(default_factory=list)
    criado_por: Optional[int] = None
    criado_por_nome: Optional[str] = None
    atualizado_por_nome: Optional[str] = None
    aprovado_por_nome: Optional[str] = None
    criado_em: Optional[datetime] = None
    atualizado_em: Optional[datetime] = None
    aprovado_em: Optional[datetime] = None


class DocumentoRevisaoResponse(BaseModel):
    id_revisao: int
    id_documento: int
    acao: str
    observacao: Optional[str] = None
    revisao: Optional[str] = None
    titulo: Optional[str] = None
    categoria: Optional[str] = None
    situacao: Optional[str] = None
    status: Optional[str] = None
    alterado_por_id: Optional[int] = None
    alterado_por_nome: Optional[str] = None
    criado_em: Optional[datetime] = None
    snapshot: dict[str, Any] = Field(default_factory=dict)


class DocumentoRef(BaseModel):
    id_documento: int
    codigo: str
    titulo: str
    categoria: Optional[str] = None
    categoria_label: Optional[str] = None
    status: Optional[str] = None
    status_label: Optional[str] = None
    revisao: Optional[str] = None
    tem_arquivo: bool = False
    url_externa: Optional[str] = None


class GuiaResponse(BaseModel):
    id_guia: int
    titulo: str
    tema: Optional[str] = None
    tema_label: Optional[str] = None
    descricao: str
    situacao_operacional: Optional[str] = None
    informacoes_principais: Optional[str] = None
    referencias_paginas: Optional[str] = None
    restricoes_observacoes: Optional[str] = None
    link_documento_oficial: Optional[str] = None
    palavras_chave: list[str] = Field(default_factory=list)
    status: str
    status_label: str
    instalacoes: list[InstalacaoRef] = Field(default_factory=list)
    documentos_referencia: list[DocumentoRef] = Field(default_factory=list)
    criado_por: Optional[int] = None
    criado_por_nome: Optional[str] = None
    atualizado_por_nome: Optional[str] = None
    aprovado_por_nome: Optional[str] = None
    criado_em: Optional[datetime] = None
    atualizado_em: Optional[datetime] = None
    aprovado_em: Optional[datetime] = None


class GuiaCreate(BaseModel):
    titulo: str = Field(min_length=2, max_length=255)
    tema: Optional[str] = None
    descricao: str = Field(min_length=2)
    situacao_operacional: Optional[str] = None
    informacoes_principais: Optional[str] = None
    referencias_paginas: Optional[str] = None
    restricoes_observacoes: Optional[str] = None
    link_documento_oficial: Optional[str] = None
    palavras_chave: list[str] = Field(default_factory=list)
    instalacoes_ids: list[int] = Field(default_factory=list)
    documentos_ids: list[int] = Field(default_factory=list)
    status: str = "RASCUNHO"


class GuiaUpdate(BaseModel):
    titulo: Optional[str] = Field(default=None, min_length=2, max_length=255)
    tema: Optional[str] = None
    descricao: Optional[str] = None
    situacao_operacional: Optional[str] = None
    informacoes_principais: Optional[str] = None
    referencias_paginas: Optional[str] = None
    restricoes_observacoes: Optional[str] = None
    link_documento_oficial: Optional[str] = None
    palavras_chave: Optional[list[str]] = None
    instalacoes_ids: Optional[list[int]] = None
    documentos_ids: Optional[list[int]] = None
    status: Optional[str] = None


class StatusUpdate(BaseModel):
    status: str
    situacao: Optional[str] = None


class BuscaResponse(BaseModel):
    termo: Optional[str] = None
    total_documentos: int = 0
    total_guias: int = 0
    documentos: list[DocumentoResponse] = Field(default_factory=list)
    guias: list[GuiaResponse] = Field(default_factory=list)


class InstalacaoResumo(BaseModel):
    id_subestacao: int
    nome: str
    tipo_instalacao: Optional[str] = None
    tensao_kv: Optional[float] = None
    localizacao: Optional[str] = None
    concessionaria: Optional[str] = None
    total_documentos: int = 0
    total_guias: int = 0
    total_ativos: int = 0


class InstalacaoDetalhe(InstalacaoResumo):
    documentos: list[DocumentoResponse] = Field(default_factory=list)
    guias: list[GuiaResponse] = Field(default_factory=list)


class RagTrechoResponse(BaseModel):
    origem_tipo: str
    origem_id: int
    codigo: Optional[str] = None
    referencia: Optional[str] = None
    titulo: Optional[str] = None
    categoria: Optional[str] = None
    categoria_label: Optional[str] = None
    tema: Optional[str] = None
    tema_label: Optional[str] = None
    revisao: Optional[str] = None
    orgao_emissor: Optional[str] = None
    pagina_inicio: Optional[int] = None
    pagina_fim: Optional[int] = None
    conteudo: str
    score: float = 0
    score_lexical: float = 0
    score_semantico: float = 0
    tem_arquivo: bool = False
    url_externa: Optional[str] = None
    link_documento_oficial: Optional[str] = None
    instalacoes: list[str] = Field(default_factory=list)


class RagBuscaResponse(BaseModel):
    consulta: str
    total: int = 0
    modo: str = "hibrido_lexical_semantico"
    trechos: list[RagTrechoResponse] = Field(default_factory=list)
    mensagem: Optional[str] = None
    aviso: str = (
        "Trechos retornados exclusivamente de documentos publicados e guias aprovados no ENGVI, "
        "com busca híbrida (lexical + semântica) e referências verificáveis. "
        "Não há geração de texto por IA; o conteúdo não substitui as instruções oficiais "
        "nem autoriza manobras."
    )


class MensagemResponse(BaseModel):
    message: str


class DocumentoCreateResponse(DocumentoResponse):
    model_config = ConfigDict(from_attributes=True)
