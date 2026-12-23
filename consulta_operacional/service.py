"""Regras de negócio da Central de Consulta Operacional."""

import base64
import json
import math
import os
import re
import sys
import time
import unicodedata
import zlib
from array import array
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, load_only, noload, selectinload

from consulta_operacional import catalogo, schemas
from consulta_operacional.models import (
    ConsultaDocumento,
    ConsultaDocumentoRevisao,
    ConsultaGuia,
    ConsultaRagTrecho,
    consulta_documento_instalacao,
    consulta_guia_documento,
    consulta_guia_instalacao,
)
from models.Ativo import Ativo
from models.auth_models import Usuario
from models.instalacao_models import Subestacao

PASTA_UPLOADS = Path(
    os.getenv(
        "CONSULTA_OPERACIONAL_UPLOAD_DIR",
        Path(__file__).resolve().parent.parent / "saida" / "consulta_operacional",
    )
).resolve()
TAMANHO_MAXIMO_ARQUIVO = 60 * 1024 * 1024
TAMANHO_TRECHO = 1200
SOBREPOSICAO_TRECHO = 150

# Embeddings locais determinísticos (sem API/serviço externo): feature hashing
# de palavras, bigramas, códigos e n-gramas de caracteres, normalizado em L2.
EMBEDDING_MODELO = "hash-v1"
EMBEDDING_DIMENSAO = 1024
# Similaridade mínima (cosseno) para aceitar trecho encontrado apenas por
# similaridade semântica (sem nenhuma correspondência lexical).
LIMIAR_SEMANTICO_RAG = 0.24
_PESO_LEXICAL_RAG = 0.80
_PESO_SEMANTICO_RAG = 0.20
_ESCALA_SEMANTICA_RAG = 1.0 / 0.55
# Peso máximo de trechos encontrados apenas por similaridade semântica.
_PESO_SOMENTE_SEMANTICO_RAG = 0.60
# Quantidade máxima de candidatos lexicais pontuados por consulta.
_LIMITE_CANDIDATOS_LEXICOS_RAG = 300
# Relevância mínima para aceitar um resultado da pesquisa inteligente; evita
# devolver trechos fracos (um termo comum isolado) como se fossem evidência.
_SCORE_MINIMO_RAG = 0.16

# Palavras adicionais (perguntas em linguagem natural) ignoradas na pesquisa
# inteligente. Mantém-se "se" porque é a sigla de subestação no ENGVI.
STOPWORDS_RAG = frozenset(
    {
        "como",
        "qual",
        "quais",
        "quando",
        "onde",
        "porque",
        "por",
        "apos",
        "antes",
        "durante",
        "entre",
        "pode",
        "podem",
        "deve",
        "devem",
        "fazer",
        "feito",
        "faz",
        "ser",
        "sao",
        "esta",
        "estao",
        "este",
        "isso",
        "isto",
        "seu",
        "sua",
        "seus",
        "suas",
        "mais",
        "menos",
        "muito",
        "pouco",
        "entao",
        "tambem",
        "apenas",
        "cada",
        "todo",
        "toda",
        "todos",
        "todas",
        "outro",
        "outra",
        "preciso",
        "quero",
        "saber",
        "realizar",
        "realiza",
        "proceder",
        "sem",
        "tratar",
        "trata",
        "existe",
        "ha",
    }
)

# Palavras vazias usadas apenas nas features dos embeddings (não afetam a
# busca lexical nem os filtros).
STOPWORDS_EMBEDDING = frozenset(
    {
        "a", "o", "as", "os", "ao", "aos", "de", "da", "do", "das", "dos",
        "em", "no", "na", "nos", "nas", "para", "por", "com", "e", "ou",
        "um", "uma", "uns", "umas", "que", "se", "como", "qual", "quais",
        "quando", "onde", "porque", "apos", "antes", "durante", "entre",
        "pode", "podem", "deve", "devem", "ser", "sao", "esta", "estao",
        "seu", "sua", "seus", "suas", "mais", "menos", "muito", "pouco",
        "entao", "tambem", "apenas", "cada", "todo", "toda", "todos",
        "todas", "outro", "outra", "isso", "isto", "nao", "sim",
    }
)


# ---------------------------------------------------------------------------
# Helpers gerais
# ---------------------------------------------------------------------------

def usuario_gerencia(usuario: Optional[Usuario]) -> bool:
    role = (getattr(usuario, "role", "") or "").strip().lower()
    return role in catalogo.ROLES_GESTAO


def usuario_pode_excluir(usuario: Optional[Usuario]) -> bool:
    role = (getattr(usuario, "role", "") or "").strip().lower()
    return role in catalogo.ROLES_EXCLUSAO


def _agora() -> datetime:
    return datetime.utcnow()


def normalizar_texto(valor: Optional[str]) -> str:
    texto = unicodedata.normalize("NFKD", valor or "")
    texto = "".join(ch for ch in texto if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", texto).strip().lower()


def parse_data(valor: Optional[str], campo: str = "data") -> Optional[date]:
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    try:
        return date.fromisoformat(texto[:10])
    except ValueError as exc:
        raise HTTPException(400, f"Data inválida em {campo}. Use o formato YYYY-MM-DD.") from exc


def parse_ids(valor: Any) -> list[int]:
    if valor is None:
        return []
    if isinstance(valor, (list, tuple, set)):
        itens = list(valor)
    else:
        texto = str(valor).strip()
        if not texto:
            return []
        if texto.startswith("["):
            try:
                itens = json.loads(texto)
            except json.JSONDecodeError as exc:
                raise HTTPException(400, "Lista de identificadores inválida") from exc
        else:
            itens = re.split(r"[,;]", texto)
    ids: list[int] = []
    for item in itens:
        if item is None or str(item).strip() == "":
            continue
        try:
            numero = int(item)
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "Identificador inválido na lista") from exc
        if numero not in ids:
            ids.append(numero)
    return ids


def parse_palavras_chave(valor: Any) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, (list, tuple, set)):
        itens = [str(item) for item in valor]
    else:
        itens = re.split(r"[,;\n]", str(valor))
    vistas: list[str] = []
    for item in itens:
        chave = re.sub(r"\s+", " ", item).strip()
        if chave and chave.lower() not in {v.lower() for v in vistas}:
            vistas.append(chave)
    return vistas


def serializar_palavras(valor: Optional[str]) -> list[str]:
    return parse_palavras_chave(valor or "")


def nomes_usuarios(db: Session, ids: list[Optional[int]]) -> dict[int, str]:
    unicos = sorted({int(i) for i in ids if i})
    if not unicos:
        return {}
    usuarios = db.query(Usuario).filter(Usuario.id.in_(unicos)).all()
    return {usuario.id: usuario.nome for usuario in usuarios}


def usuario_nome(nomes: dict[int, str], usuario: Optional[Usuario]) -> Optional[str]:
    if usuario is None:
        return None
    return getattr(usuario, "nome", None) or nomes.get(getattr(usuario, "id", 0))


def serializar_instalacao_ref(instalacao: Subestacao) -> schemas.InstalacaoRef:
    return schemas.InstalacaoRef(
        id_subestacao=instalacao.id_subestacao,
        nome=instalacao.nome,
        tipo_instalacao=getattr(instalacao, "tipo_instalacao", None),
        tensao_kv=float(instalacao.tensao_kv) if instalacao.tensao_kv is not None else None,
    )


def _snapshot_documento(doc: ConsultaDocumento) -> dict[str, Any]:
    def iso(valor: Optional[date]) -> Optional[str]:
        return valor.isoformat() if valor else None

    return {
        "codigo": doc.codigo,
        "titulo": doc.titulo,
        "categoria": doc.categoria,
        "orgao_emissor": doc.orgao_emissor,
        "revisao": doc.revisao,
        "data_publicacao": iso(doc.data_publicacao),
        "vigencia_inicio": iso(doc.vigencia_inicio),
        "vigencia_fim": iso(doc.vigencia_fim),
        "situacao": doc.situacao,
        "status": doc.status,
        "tema": doc.tema,
        "descricao": doc.descricao,
        "palavras_chave": serializar_palavras(doc.palavras_chave),
        "url_externa": doc.url_externa,
        "arquivo_nome_original": doc.arquivo_nome_original,
        "arquivo_tamanho": doc.arquivo_tamanho,
        "instalacoes_ids": sorted(i.id_subestacao for i in (doc.instalacoes or [])),
    }


def serializar_documento(
    doc: ConsultaDocumento,
    nomes: Optional[dict[int, str]] = None,
    incluir_conteudo_rag: bool = False,
) -> schemas.DocumentoResponse:
    nomes = nomes or {}
    return schemas.DocumentoResponse(
        id_documento=doc.id_documento,
        codigo=doc.codigo,
        titulo=doc.titulo,
        categoria=doc.categoria,
        categoria_label=catalogo.CATEGORIAS_LABEL.get(doc.categoria, doc.categoria),
        orgao_emissor=doc.orgao_emissor,
        revisao=doc.revisao,
        data_publicacao=doc.data_publicacao,
        vigencia_inicio=doc.vigencia_inicio,
        vigencia_fim=doc.vigencia_fim,
        situacao=doc.situacao,
        situacao_label=catalogo.SITUACOES_LABEL.get(doc.situacao, doc.situacao),
        status=doc.status,
        status_label=catalogo.STATUS_DOCUMENTO_LABEL.get(doc.status, doc.status),
        tema=doc.tema,
        tema_label=catalogo.TEMAS_LABEL.get(doc.tema) if doc.tema else None,
        descricao=doc.descricao,
        palavras_chave=serializar_palavras(doc.palavras_chave),
        url_externa=doc.url_externa,
        arquivo_nome_original=doc.arquivo_nome_original,
        arquivo_tamanho=doc.arquivo_tamanho,
        tem_arquivo=bool(doc.arquivo_nome_armazenado),
        tem_url=bool((doc.url_externa or "").strip()),
        tem_conteudo_rag=bool((doc.conteudo_rag or "").strip()),
        conteudo_rag=doc.conteudo_rag if incluir_conteudo_rag else None,
        permite_rag=bool(doc.permite_rag),
        instalacoes=[serializar_instalacao_ref(i) for i in (doc.instalacoes or [])],
        criado_por=doc.criado_por,
        criado_por_nome=nomes.get(doc.criado_por) if doc.criado_por else None,
        atualizado_por_nome=nomes.get(doc.atualizado_por) if doc.atualizado_por else None,
        aprovado_por_nome=nomes.get(doc.aprovado_por) if doc.aprovado_por else None,
        criado_em=doc.criado_em,
        atualizado_em=doc.atualizado_em,
        aprovado_em=doc.aprovado_em,
    )


def serializar_revisao(
    revisao: ConsultaDocumentoRevisao, nomes: Optional[dict[int, str]] = None
) -> schemas.DocumentoRevisaoResponse:
    nomes = nomes or {}
    try:
        snapshot = json.loads(revisao.snapshot_json) if revisao.snapshot_json else {}
    except json.JSONDecodeError:
        snapshot = {}
    return schemas.DocumentoRevisaoResponse(
        id_revisao=revisao.id_revisao,
        id_documento=revisao.id_documento,
        acao=revisao.acao,
        observacao=revisao.observacao,
        revisao=revisao.revisao,
        titulo=revisao.titulo,
        categoria=revisao.categoria,
        situacao=revisao.situacao,
        status=revisao.status,
        alterado_por_id=revisao.alterado_por,
        alterado_por_nome=nomes.get(revisao.alterado_por) if revisao.alterado_por else None,
        criado_em=revisao.criado_em,
        snapshot=snapshot if isinstance(snapshot, dict) else {},
    )


def serializar_documento_ref(doc: ConsultaDocumento) -> schemas.DocumentoRef:
    return schemas.DocumentoRef(
        id_documento=doc.id_documento,
        codigo=doc.codigo,
        titulo=doc.titulo,
        categoria=doc.categoria,
        categoria_label=catalogo.CATEGORIAS_LABEL.get(doc.categoria, doc.categoria),
        status=doc.status,
        status_label=catalogo.STATUS_DOCUMENTO_LABEL.get(doc.status, doc.status),
        revisao=doc.revisao,
        tem_arquivo=bool(doc.arquivo_nome_armazenado),
        url_externa=doc.url_externa,
    )


def serializar_guia(
    guia: ConsultaGuia, nomes: Optional[dict[int, str]] = None
) -> schemas.GuiaResponse:
    nomes = nomes or {}
    return schemas.GuiaResponse(
        id_guia=guia.id_guia,
        titulo=guia.titulo,
        tema=guia.tema,
        tema_label=catalogo.TEMAS_LABEL.get(guia.tema) if guia.tema else None,
        descricao=guia.descricao,
        situacao_operacional=guia.situacao_operacional,
        informacoes_principais=guia.informacoes_principais,
        referencias_paginas=guia.referencias_paginas,
        restricoes_observacoes=guia.restricoes_observacoes,
        link_documento_oficial=guia.link_documento_oficial,
        palavras_chave=serializar_palavras(guia.palavras_chave),
        status=guia.status,
        status_label=catalogo.STATUS_GUIA_LABEL.get(guia.status, guia.status),
        instalacoes=[serializar_instalacao_ref(i) for i in (guia.instalacoes or [])],
        documentos_referencia=[
            serializar_documento_ref(doc) for doc in (guia.documentos_referencia or [])
        ],
        criado_por=guia.criado_por,
        criado_por_nome=nomes.get(guia.criado_por) if guia.criado_por else None,
        atualizado_por_nome=nomes.get(guia.atualizado_por) if guia.atualizado_por else None,
        aprovado_por_nome=nomes.get(guia.aprovado_por) if guia.aprovado_por else None,
        criado_em=guia.criado_em,
        atualizado_em=guia.atualizado_em,
        aprovado_em=guia.aprovado_em,
    )


# ---------------------------------------------------------------------------
# Opções e serialização de listas
# ---------------------------------------------------------------------------

def obter_opcoes(db: Optional[Session] = None) -> schemas.OpcoesResponse:
    rag = schemas.RagInfo(
        habilitado=False,
        modo="preparacao",
        descricao=(
            "Estrutura de trechos documentais preparada para pesquisa inteligente (RAG). "
            "A IA não substitui instruções oficiais nem autoriza manobras."
        ),
    )
    if db is not None:
        try:
            total_embeddings = (
                db.query(func.count(ConsultaRagTrecho.id_trecho))
                .filter(ConsultaRagTrecho.embedding_modelo == EMBEDDING_MODELO)
                .scalar()
                or 0
            )
        except Exception:
            total_embeddings = 0
        if total_embeddings:
            rag = schemas.RagInfo(
                habilitado=True,
                modo="hibrido_lexical_semantico",
                descricao=(
                    "Pesquisa inteligente disponível: busca híbrida (lexical + semântica) "
                    "em trechos de documentos publicados e guias aprovados, com referências "
                    "verificáveis. Não há geração de texto por IA; o conteúdo não substitui "
                    "as instruções oficiais nem autoriza manobras."
                ),
            )
        else:
            rag = schemas.RagInfo(
                habilitado=True,
                modo="lexical",
                descricao=(
                    "Pesquisa inteligente disponível no modo lexical (embeddings ainda não "
                    "indexados). O conteúdo não substitui as instruções oficiais nem "
                    "autoriza manobras."
                ),
            )
    return schemas.OpcoesResponse(
        categorias=[schemas.CategoriaOption(**item) for item in catalogo.CATEGORIAS_DOCUMENTO],
        temas=[schemas.TemaOption(**item) for item in catalogo.TEMAS_OPERACIONAIS],
        situacoes=[schemas.CategoriaOption(**item) for item in catalogo.SITUACOES_DOCUMENTO],
        status_documento=[
            schemas.CategoriaOption(**item) for item in catalogo.STATUS_DOCUMENTO
        ],
        status_guia=[schemas.CategoriaOption(**item) for item in catalogo.STATUS_GUIA],
        rag=rag,
    )


def _serializar_documentos(
    db: Session, documentos: list[ConsultaDocumento]
) -> list[schemas.DocumentoResponse]:
    ids = []
    for doc in documentos:
        ids.extend([doc.criado_por, doc.atualizado_por, doc.aprovado_por])
    nomes = nomes_usuarios(db, ids)
    return [serializar_documento(doc, nomes) for doc in documentos]


def _serializar_guias(db: Session, guias: list[ConsultaGuia]) -> list[schemas.GuiaResponse]:
    ids = []
    for guia in guias:
        ids.extend([guia.criado_por, guia.atualizado_por, guia.aprovado_por])
    nomes = nomes_usuarios(db, ids)
    return [serializar_guia(guia, nomes) for guia in guias]


# ---------------------------------------------------------------------------
# Busca / filtros
# ---------------------------------------------------------------------------

# Palavras de ligação descartadas da consulta (após remoção de acentos).
# "se" NÃO entra: no domínio operacional é a sigla de subestação (SE BJD).
STOPWORDS_BUSCA = frozenset(
    {
        "a",
        "o",
        "as",
        "os",
        "ao",
        "aos",
        "de",
        "da",
        "do",
        "das",
        "dos",
        "em",
        "no",
        "na",
        "nos",
        "nas",
        "para",
        "por",
        "com",
        "e",
        "ou",
        "um",
        "uma",
        "uns",
        "umas",
        "que",
    }
)


def _termos_busca(q: Optional[str]) -> list[str]:
    """Normaliza a consulta em termos de busca.

    - remove acentos e normaliza travessões;
    - descarta pontuação nas pontas (ex.: ``RO-EP.BR.01.`` -> ``ro-ep.br.01``);
    - ignora palavras de ligação (``da``, ``de``, ``do``...), salvo quando a
      consulta é formada apenas por elas;
    - termos com hífen e sem ponto (ex.: ``bjd-jaiba``) são expandidos em
      subtokens (``bjd`` e ``jaiba``), permitindo achar documentos que citem
      BJD e Jaíba em campos diferentes.
    """
    texto = normalizar_texto(q).replace("–", "-").replace("—", "-").replace("−", "-")
    if not texto:
        return []
    brutos = [bruto for bruto in re.split(r"\s+", texto) if bruto.strip()]
    if len(brutos) == 1:
        # Consulta de um único token: tratada como código/termo exato
        # (ex.: ``TESTE-CONS-001``, ``RO-EP.BR.01.``), sem expandir hífens.
        token = brutos[0].strip(".,;:!?()[]{}\"'")
        return [token] if token else []
    termos: list[str] = []
    for bruto in brutos:
        token = bruto.strip(".,;:!?()[]{}\"'")
        if not token:
            continue
        if "-" in token and "." not in token:
            candidatos = [parte for parte in token.split("-") if parte]
        else:
            candidatos = [token]
        for candidato in candidatos:
            if candidato and candidato not in termos:
                termos.append(candidato)
    uteis = [termo for termo in termos if termo not in STOPWORDS_BUSCA]
    return uteis or termos


def _curto(valor: Optional[str]) -> str:
    return valor or ""


def _like(coluna, termo: str):
    return func.lower(func.coalesce(coluna, "")).like(f"%{termo}%")


def _like_rag(coluna, termo: str):
    """LIKE em texto normalizado do RAG.

    A coluna ``conteudo`` é ``NOT NULL`` e usa collation ``*_ai_ci`` do banco
    (maiúsculas/minúsculas e acentos já são ignorados), o que evita aplicar
    ``LOWER(COALESCE(...))`` sobre todos os trechos a cada consulta.
    """
    return coluna.like(f"%{termo}%")


def _temas_por_texto(termo: str) -> list[str]:
    return [
        item["key"]
        for item in catalogo.TEMAS_OPERACIONAIS
        if termo in normalizar_texto(item["label"]) or termo in normalizar_texto(item["key"])
    ]


def _variantes_busca(termo: str) -> list[str]:
    """Variantes do termo para códigos ONS escritos com ponto ou hífen.

    Ex.: ``io.pm`` também casa com ``io-pm`` (IO-PM.NE.5NE), sem alterar a
    regra de expansão de termos de ``_termos_busca``.
    """
    variantes = [termo]
    if "." in termo:
        alternativo = termo.replace(".", "-")
        if alternativo and alternativo not in variantes:
            variantes.append(alternativo)
    return variantes


def _like_algum(coluna, variantes: list[str]):
    return or_(*[_like(coluna, variante) for variante in variantes])


def _temas_in(coluna, variantes: list[str]):
    temas: list[str] = []
    for variante in variantes:
        for tema in _temas_por_texto(variante):
            if tema not in temas:
                temas.append(tema)
    return coluna.in_(temas) if temas else None


def _combinar_pesos(pesos: list):
    total = None
    for peso in pesos:
        total = peso if total is None else total + peso
    return total


def _condicao_busca_documento(termo: str):
    variantes = _variantes_busca(termo)
    campos = [
        _like_algum(ConsultaDocumento.codigo, variantes),
        _like_algum(ConsultaDocumento.titulo, variantes),
        _like_algum(ConsultaDocumento.descricao, variantes),
        _like_algum(ConsultaDocumento.palavras_chave, variantes),
        _like_algum(ConsultaDocumento.orgao_emissor, variantes),
        _like_algum(ConsultaDocumento.revisao, variantes),
        _like_algum(ConsultaDocumento.tema, variantes),
        _like_algum(ConsultaDocumento.conteudo_rag, variantes),
        ConsultaDocumento.instalacoes.any(
            or_(
                *[
                    or_(
                        _like(Subestacao.nome, variante),
                        _like(Subestacao.localizacao, variante),
                    )
                    for variante in variantes
                ]
            )
        ),
    ]
    temas = _temas_in(ConsultaDocumento.tema, variantes)
    if temas is not None:
        campos.append(temas)
    return or_(*campos)


def _condicao_busca_guia(termo: str):
    variantes = _variantes_busca(termo)
    campos = [
        _like_algum(ConsultaGuia.titulo, variantes),
        _like_algum(ConsultaGuia.descricao, variantes),
        _like_algum(ConsultaGuia.situacao_operacional, variantes),
        _like_algum(ConsultaGuia.informacoes_principais, variantes),
        _like_algum(ConsultaGuia.referencias_paginas, variantes),
        _like_algum(ConsultaGuia.restricoes_observacoes, variantes),
        _like_algum(ConsultaGuia.palavras_chave, variantes),
        _like_algum(ConsultaGuia.tema, variantes),
        ConsultaGuia.instalacoes.any(
            or_(
                *[
                    or_(
                        _like(Subestacao.nome, variante),
                        _like(Subestacao.localizacao, variante),
                    )
                    for variante in variantes
                ]
            )
        ),
        ConsultaGuia.documentos_referencia.any(
            or_(
                *[
                    or_(
                        _like(ConsultaDocumento.codigo, variante),
                        _like(ConsultaDocumento.titulo, variante),
                    )
                    for variante in variantes
                ]
            )
        ),
    ]
    temas = _temas_in(ConsultaGuia.tema, variantes)
    if temas is not None:
        campos.append(temas)
    return or_(*campos)


def _peso_termo_documento(termo: str):
    variantes = _variantes_busca(termo)
    cond_texto = or_(
        _like_algum(ConsultaDocumento.descricao, variantes),
        _like_algum(ConsultaDocumento.palavras_chave, variantes),
        _like_algum(ConsultaDocumento.tema, variantes),
        _like_algum(ConsultaDocumento.orgao_emissor, variantes),
        _like_algum(ConsultaDocumento.revisao, variantes),
    )
    temas = _temas_in(ConsultaDocumento.tema, variantes)
    if temas is not None:
        cond_texto = or_(cond_texto, temas)
    cond_instalacao = ConsultaDocumento.instalacoes.any(
        or_(
            *[
                or_(
                    _like(Subestacao.nome, variante),
                    _like(Subestacao.localizacao, variante),
                )
                for variante in variantes
            ]
        )
    )
    return case(
        (
            func.lower(func.coalesce(ConsultaDocumento.codigo, "")).in_(variantes),
            100,
        ),
        (_like_algum(ConsultaDocumento.codigo, variantes), 60),
        (_like_algum(ConsultaDocumento.titulo, variantes), 35),
        (cond_texto, 20),
        (cond_instalacao, 8),
        (_like_algum(ConsultaDocumento.conteudo_rag, variantes), 4),
        else_=0,
    )


def _peso_termo_guia(termo: str):
    variantes = _variantes_busca(termo)
    cond_texto = or_(
        _like_algum(ConsultaGuia.descricao, variantes),
        _like_algum(ConsultaGuia.situacao_operacional, variantes),
        _like_algum(ConsultaGuia.informacoes_principais, variantes),
        _like_algum(ConsultaGuia.referencias_paginas, variantes),
        _like_algum(ConsultaGuia.restricoes_observacoes, variantes),
        _like_algum(ConsultaGuia.palavras_chave, variantes),
        _like_algum(ConsultaGuia.tema, variantes),
    )
    temas = _temas_in(ConsultaGuia.tema, variantes)
    if temas is not None:
        cond_texto = or_(cond_texto, temas)
    cond_documentos = ConsultaGuia.documentos_referencia.any(
        or_(
            *[
                or_(
                    _like(ConsultaDocumento.codigo, variante),
                    _like(ConsultaDocumento.titulo, variante),
                )
                for variante in variantes
            ]
        )
    )
    cond_instalacao = ConsultaGuia.instalacoes.any(
        or_(
            *[
                or_(
                    _like(Subestacao.nome, variante),
                    _like(Subestacao.localizacao, variante),
                )
                for variante in variantes
            ]
        )
    )
    return case(
        (_like_algum(ConsultaGuia.titulo, variantes), 50),
        (cond_texto, 25),
        (cond_documentos, 15),
        (cond_instalacao, 8),
        else_=0,
    )


def _pontuacao_busca_documento(termos: list[str]):
    return _combinar_pesos([_peso_termo_documento(termo) for termo in termos])


def _pontuacao_busca_guia(termos: list[str]):
    return _combinar_pesos([_peso_termo_guia(termo) for termo in termos])


def _aplicar_busca_em_query(
    query, q: Optional[str], construtor_condicao, construtor_pontuacao=None
):
    """Aplica a busca textual com relaxamento progressivo e relevância.

    1. Todos os termos são exigidos (AND). É o caminho para consultas exatas,
       como um código documental (``RO-EP.BR.01.``).
    2. Se nenhum registro casar com todos os termos (ex.: ``IO.PM da SE BJD``,
       cujo código oficial usa hífen), relaxa para "qualquer termo", ordenando
       primeiro os registros mais relevantes (código/título antes de texto
       integral e instalação).
    """
    termos = _termos_busca(q)
    if not termos:
        return query
    condicoes = [construtor_condicao(termo) for termo in termos]
    if len(condicoes) == 1:
        query = query.filter(condicoes[0])
    else:
        estrita = query.filter(and_(*condicoes))
        if estrita.limit(1).first() is not None:
            query = estrita
        else:
            query = query.filter(or_(*condicoes))
    if construtor_pontuacao is not None:
        pontuacao = construtor_pontuacao(termos)
        if pontuacao is not None:
            query = query.order_by(pontuacao.desc())
    return query


def _aplicar_busca_documentos(query, q: Optional[str]):
    return _aplicar_busca_em_query(
        query, q, _condicao_busca_documento, _pontuacao_busca_documento
    )


def _aplicar_busca_guias(query, q: Optional[str]):
    return _aplicar_busca_em_query(
        query, q, _condicao_busca_guia, _pontuacao_busca_guia
    )


def _query_documentos(
    db: Session,
    usuario: Optional[Usuario],
    busca: Optional[str] = None,
    categoria: Optional[str] = None,
    tema: Optional[str] = None,
    id_subestacao: Optional[int] = None,
    situacao: Optional[str] = None,
    status: Optional[str] = None,
    apenas_publicados: bool = False,
):
    query = db.query(ConsultaDocumento).options(selectinload(ConsultaDocumento.instalacoes))
    gerencia = usuario_gerencia(usuario)
    if apenas_publicados or not gerencia:
        query = query.filter(ConsultaDocumento.status == "PUBLICADO")
    elif status:
        query = query.filter(ConsultaDocumento.status == status.strip().upper())
    if categoria:
        query = query.filter(ConsultaDocumento.categoria == categoria.strip().upper())
    if tema:
        query = query.filter(ConsultaDocumento.tema == tema.strip())
    if situacao:
        query = query.filter(ConsultaDocumento.situacao == situacao.strip().upper())
    if id_subestacao:
        query = query.filter(
            ConsultaDocumento.instalacoes.any(
                Subestacao.id_subestacao == int(id_subestacao)
            )
        )
    if busca and busca.strip():
        termos_busca = _termos_busca(busca)
        codigo_exato = False
        if len(termos_busca) == 1:
            # Consulta de código exato (ex.: RO-EP.BR.01.) devolve o próprio
            # documento, sem misturar outros documentos que apenas o citam.
            exata = query.filter(
                func.lower(func.coalesce(ConsultaDocumento.codigo, ""))
                == termos_busca[0]
            )
            if exata.limit(1).first() is not None:
                query = exata
                codigo_exato = True
        if not codigo_exato:
            query = _aplicar_busca_documentos(query, busca)
    return query.order_by(
        ConsultaDocumento.atualizado_em.desc(), ConsultaDocumento.id_documento.desc()
    )


def _query_guias(
    db: Session,
    usuario: Optional[Usuario],
    busca: Optional[str] = None,
    tema: Optional[str] = None,
    id_subestacao: Optional[int] = None,
    status: Optional[str] = None,
    apenas_aprovados: bool = False,
):
    query = (
        db.query(ConsultaGuia)
        .options(
            selectinload(ConsultaGuia.instalacoes),
            selectinload(ConsultaGuia.documentos_referencia),
        )
    )
    gerencia = usuario_gerencia(usuario)
    if apenas_aprovados or not gerencia:
        query = query.filter(ConsultaGuia.status == "APROVADO")
    elif status:
        query = query.filter(ConsultaGuia.status == status.strip().upper())
    if tema:
        query = query.filter(ConsultaGuia.tema == tema.strip())
    if id_subestacao:
        query = query.filter(
            ConsultaGuia.instalacoes.any(Subestacao.id_subestacao == int(id_subestacao))
        )
    if busca and busca.strip():
        query = _aplicar_busca_guias(query, busca)
    return query.order_by(
        ConsultaGuia.atualizado_em.desc(), ConsultaGuia.id_guia.desc()
    )


def listar_documentos(
    db: Session,
    usuario: Optional[Usuario],
    busca: Optional[str] = None,
    categoria: Optional[str] = None,
    tema: Optional[str] = None,
    id_subestacao: Optional[int] = None,
    situacao: Optional[str] = None,
    status: Optional[str] = None,
    apenas_publicados: bool = False,
) -> list[schemas.DocumentoResponse]:
    documentos = _query_documentos(
        db,
        usuario,
        busca=busca,
        categoria=categoria,
        tema=tema,
        id_subestacao=id_subestacao,
        situacao=situacao,
        status=status,
        apenas_publicados=apenas_publicados,
    ).all()
    return _serializar_documentos(db, documentos)


def listar_guias(
    db: Session,
    usuario: Optional[Usuario],
    busca: Optional[str] = None,
    tema: Optional[str] = None,
    id_subestacao: Optional[int] = None,
    status: Optional[str] = None,
    apenas_aprovados: bool = False,
) -> list[schemas.GuiaResponse]:
    guias = _query_guias(
        db,
        usuario,
        busca=busca,
        tema=tema,
        id_subestacao=id_subestacao,
        status=status,
        apenas_aprovados=apenas_aprovados,
    ).all()
    return _serializar_guias(db, guias)


def buscar(
    db: Session,
    usuario: Optional[Usuario],
    q: Optional[str] = None,
    categoria: Optional[str] = None,
    tema: Optional[str] = None,
    id_subestacao: Optional[int] = None,
) -> schemas.BuscaResponse:
    documentos = _serializar_documentos(
        db,
        _query_documentos(
            db,
            usuario,
            busca=q,
            categoria=categoria,
            tema=tema,
            id_subestacao=id_subestacao,
            apenas_publicados=True,
        ).all(),
    )
    categoria_norm = (categoria or "").strip().upper() or None
    # Guias não pertencem às categorias documentais ONS/RO/IO/internos/emergência:
    # ao filtrar por uma dessas categorias, a busca retorna apenas documentos.
    # A categoria "Guias de consulta rápida" (GUIA_CONSULTA_RAPIDA) abrange os
    # guias aprovados (além de eventuais documentos cadastrados nela).
    incluir_guias = not categoria_norm or categoria_norm == "GUIA_CONSULTA_RAPIDA"
    guias = (
        _serializar_guias(
            db,
            _query_guias(
                db,
                usuario,
                busca=q,
                tema=tema,
                id_subestacao=id_subestacao,
                apenas_aprovados=True,
            ).all(),
        )
        if incluir_guias
        else []
    )
    return schemas.BuscaResponse(
        termo=q,
        total_documentos=len(documentos),
        total_guias=len(guias),
        documentos=documentos,
        guias=guias,
    )


# ---------------------------------------------------------------------------
# RAG (preparação)
# ---------------------------------------------------------------------------

def gerar_trechos(
    texto: Optional[str],
    tamanho: int = TAMANHO_TRECHO,
    sobreposicao: int = SOBREPOSICAO_TRECHO,
) -> list[str]:
    normalizado = re.sub(r"\r\n?", "\n", texto or "").strip()
    if not normalizado:
        return []
    if len(normalizado) <= tamanho:
        return [normalizado]
    paragrafos = [p.strip() for p in re.split(r"\n\s*\n", normalizado) if p.strip()]
    trechos: list[str] = []
    atual = ""
    for paragrafo in paragrafos:
        if len(paragrafo) > tamanho:
            if atual:
                trechos.append(atual)
                atual = ""
            inicio = 0
            while inicio < len(paragrafo):
                fim = inicio + tamanho
                trechos.append(paragrafo[inicio:fim].strip())
                if fim >= len(paragrafo):
                    break
                inicio = fim - sobreposicao
            continue
        candidato = f"{atual}\n\n{paragrafo}" if atual else paragrafo
        if len(candidato) <= tamanho:
            atual = candidato
        else:
            if atual:
                trechos.append(atual)
            atual = paragrafo
    if atual:
        trechos.append(atual)
    return [trecho for trecho in trechos if trecho]


# ---------------------------------------------------------------------------
# Extração paginada de PDF e embeddings locais
# ---------------------------------------------------------------------------

def _limpar_texto_pagina(texto: str) -> str:
    texto = texto or ""
    for marcador in ("\uf0b7", "\uf0a7", "\uf0d8", "\uf0fc"):
        texto = texto.replace(marcador, "• ")
    texto = "".join(
        ch for ch in texto if ch not in "\x00" and not ("\ue000" <= ch <= "\uf8ff")
    )
    texto = texto.replace("\u00a0", " ")
    texto = re.sub(r"[ \t]+\n", "\n", texto)
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    return texto.strip()


def extrair_paginas_pdf(
    conteudo: Optional[bytes] = None,
    caminho: Optional[Path] = None,
) -> list[str]:
    """Extrai o texto de cada página do PDF (mantendo o índice das páginas)."""
    if conteudo is None and caminho is None:
        return []
    if conteudo is None and not Path(caminho).is_file():
        return []
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        try:
            import fitz  # type: ignore
        except ImportError:
            return []
    try:
        if conteudo is not None:
            documento = fitz.open(stream=conteudo, filetype="pdf")
        else:
            documento = fitz.open(str(caminho))
    except Exception:
        return []
    try:
        paginas: list[str] = []
        for pagina in documento:
            paginas.append(_limpar_texto_pagina(pagina.get_text("text") or ""))
        return paginas
    except Exception:
        return []
    finally:
        documento.close()


def gerar_trechos_paginados(
    paginas: list[str],
    tamanho: int = TAMANHO_TRECHO,
    sobreposicao: int = SOBREPOSICAO_TRECHO,
) -> list[tuple[str, int, int]]:
    """Gera trechos preservando a página inicial e final de cada trecho."""
    blocos: list[tuple[str, int]] = []
    for indice, pagina in enumerate(paginas or [], start=1):
        normalizada = re.sub(r"\r\n?", "\n", pagina or "").strip()
        if not normalizada:
            continue
        paragrafos = [
            p.strip() for p in re.split(r"\n\s*\n", normalizada) if p.strip()
        ]
        for paragrafo in paragrafos:
            if len(paragrafo) > tamanho:
                inicio = 0
                while inicio < len(paragrafo):
                    fim = inicio + tamanho
                    segmento = paragrafo[inicio:fim].strip()
                    if segmento:
                        blocos.append((segmento, indice))
                    if fim >= len(paragrafo):
                        break
                    inicio = fim - sobreposicao
            else:
                blocos.append((paragrafo, indice))

    trechos: list[tuple[str, int, int]] = []
    atual = ""
    pagina_inicio: Optional[int] = None
    pagina_fim: Optional[int] = None
    for bloco, pagina_num in blocos:
        candidato = f"{atual}\n\n{bloco}" if atual else bloco
        if len(candidato) <= tamanho:
            atual = candidato
            if pagina_inicio is None:
                pagina_inicio = pagina_num
            pagina_fim = pagina_num
        else:
            if atual and pagina_inicio is not None and pagina_fim is not None:
                trechos.append((atual, pagina_inicio, pagina_fim))
            atual = bloco
            pagina_inicio = pagina_num
            pagina_fim = pagina_num
    if atual and pagina_inicio is not None and pagina_fim is not None:
        trechos.append((atual, pagina_inicio, pagina_fim))
    return trechos


def _paginas_documento(doc: ConsultaDocumento) -> Optional[list[str]]:
    """Devolve páginas do PDF (ou texto separado por ``\\f``), se disponíveis."""
    caminho = caminho_arquivo_documento(doc)
    if caminho and caminho.suffix.lower() == ".pdf":
        try:
            paginas = extrair_paginas_pdf(caminho=caminho)
        except Exception:
            paginas = []
        if any((pagina or "").strip() for pagina in paginas):
            return paginas
    texto = (doc.conteudo_rag or "").strip() or (doc.descricao or "").strip()
    if texto and "\f" in texto:
        return texto.split("\f")
    return None


def _obter_numpy():
    try:
        import numpy as np  # type: ignore

        return np
    except Exception:  # pragma: no cover - fallback sem numpy
        return None


def _features_embedding(texto: Optional[str]) -> dict[str, float]:
    bruto = (
        normalizar_texto(texto)
        .replace("–", "-")
        .replace("—", "-")
        .replace("−", "-")
    )
    if not bruto:
        return {}
    tokens = re.findall(r"[a-z0-9]+", bruto)
    uteis = [
        token
        for token in tokens
        if len(token) >= 2 and token not in STOPWORDS_EMBEDDING
    ]
    features: dict[str, float] = {}

    def adicionar(chave: str, peso: float) -> None:
        features[chave] = features.get(chave, 0.0) + peso

    for token in uteis:
        adicionar(f"w:{token}", 1.0)
    for indice in range(len(uteis) - 1):
        adicionar(f"b:{uteis[indice]}_{uteis[indice + 1]}", 0.7)
    for codigo in re.findall(r"[a-z0-9]+(?:[.\-][a-z0-9]+)+", bruto):
        adicionar(f"c:{codigo}", 1.4)
        for parte in re.split(r"[.\-]", codigo):
            if parte and len(parte) >= 2 and parte not in STOPWORDS_EMBEDDING:
                adicionar(f"w:{parte}", 0.55)
    for token in uteis:
        if len(token) >= 5:
            for indice in range(len(token) - 3):
                adicionar(f"g:{token[indice:indice + 4]}", 0.35)
    return features


def gerar_vetor_embedding(texto: Optional[str]) -> list[float]:
    """Gera embedding local determinístico (feature hashing + normalização L2)."""
    vetor = [0.0] * EMBEDDING_DIMENSAO
    for chave, peso in _features_embedding(texto).items():
        hash_ = zlib.crc32(chave.encode("utf-8")) & 0xFFFFFFFF
        indice = hash_ % EMBEDDING_DIMENSAO
        sinal = 1.0 if ((hash_ >> 16) & 1) == 0 else -1.0
        vetor[indice] += sinal * peso
    norma = math.sqrt(sum(valor * valor for valor in vetor))
    if norma > 0:
        vetor = [valor / norma for valor in vetor]
    return vetor


def serializar_embedding(
    vetor: list[float], modelo: str = EMBEDDING_MODELO
) -> str:
    maximo = max((abs(valor) for valor in vetor), default=0.0)
    if maximo <= 0:
        escala = 0.0
        quantizado = array("b", [0] * len(vetor))
    else:
        escala = maximo / 127.0
        quantizado = array(
            "b",
            (
                max(-127, min(127, int(round(valor / escala))))
                for valor in vetor
            ),
        )
    if sys.byteorder != "little":  # pragma: no cover
        quantizado.byteswap()
    payload = {
        "modelo": modelo,
        "dim": len(vetor),
        "escala": escala,
        "vetor": base64.b64encode(quantizado.tobytes()).decode("ascii"),
    }
    return json.dumps(payload, separators=(",", ":"))


def gerar_embedding_json(texto: Optional[str]) -> str:
    return serializar_embedding(gerar_vetor_embedding(texto))


def _parse_embedding_json(
    payload_json: Optional[str],
) -> Optional[tuple[str, int, float, bytes]]:
    if not payload_json:
        return None
    try:
        objeto = json.loads(payload_json)
        if not isinstance(objeto, dict):
            return None
        modelo = str(objeto.get("modelo") or "")
        dimensao = int(objeto.get("dim") or 0)
        escala = float(objeto.get("escala") or 0.0)
        bruto = base64.b64decode(str(objeto.get("vetor") or ""))
    except Exception:
        return None
    if dimensao <= 0 or len(bruto) != dimensao:
        return None
    return modelo, dimensao, escala, bruto


def decodificar_embedding(payload_json: Optional[str]) -> Optional[list[float]]:
    parsed = _parse_embedding_json(payload_json)
    if parsed is None:
        return None
    _modelo, _dimensao, escala, bruto = parsed
    quantizado = array("b")
    quantizado.frombytes(bruto)
    if sys.byteorder != "little":  # pragma: no cover
        quantizado.byteswap()
    return [float(valor) * escala for valor in quantizado]


def _decodificar_embedding_numpy(payload_json: Optional[str], np):
    parsed = _parse_embedding_json(payload_json)
    if parsed is None:
        return None
    _modelo, _dimensao, escala, bruto = parsed
    return np.frombuffer(bruto, dtype=np.int8).astype(np.float32) * escala


def similaridade_cosseno(vetor_a, vetor_b) -> float:
    if vetor_a is None or vetor_b is None:
        return 0.0
    if len(vetor_a) != len(vetor_b) or not len(vetor_a):
        return 0.0
    produto = sum(float(a) * float(b) for a, b in zip(vetor_a, vetor_b))
    norma_a = math.sqrt(sum(float(a) * float(a) for a in vetor_a))
    norma_b = math.sqrt(sum(float(b) * float(b) for b in vetor_b))
    if norma_a <= 0 or norma_b <= 0:
        return 0.0
    return produto / (norma_a * norma_b)


# ---------------------------------------------------------------------------
# RAG (indexação e busca híbrida lexical + semântica)
# ---------------------------------------------------------------------------

_CACHE_EMBEDDINGS_RAG: dict[str, Any] = {"chave": None}
# Curto TTL para detectar reindexações feitas por outro processo sem consultar
# a assinatura do banco a cada busca.
_TTL_CACHE_EMBEDDINGS_RAG = 5.0


def invalidar_cache_embeddings_rag() -> None:
    global _CACHE_EMBEDDINGS_RAG
    _CACHE_EMBEDDINGS_RAG = {"chave": None}


def _assinatura_embeddings(db: Session) -> tuple:
    try:
        bind = db.get_bind()
        url = str(getattr(bind, "url", "")) if bind is not None else ""
    except Exception:  # pragma: no cover
        url = ""
    linha = (
        db.query(
            func.count(ConsultaRagTrecho.id_trecho),
            func.max(ConsultaRagTrecho.id_trecho),
            func.max(ConsultaRagTrecho.criado_em),
        )
        .filter(
            ConsultaRagTrecho.embedding_modelo == EMBEDDING_MODELO,
            ConsultaRagTrecho.embedding_json.isnot(None),
        )
        .one()
    )
    return (url, int(linha[0] or 0), int(linha[1] or 0), str(linha[2] or ""))


def _carregar_cache_embeddings(db: Session) -> Optional[dict[str, Any]]:
    global _CACHE_EMBEDDINGS_RAG
    agora = time.monotonic()
    cache_atual = _CACHE_EMBEDDINGS_RAG
    if (
        cache_atual.get("chave") is not None
        and agora < float(cache_atual.get("expira", 0.0))
    ):
        return cache_atual
    try:
        chave = _assinatura_embeddings(db)
    except Exception:  # pragma: no cover - degrada para busca lexical
        return None
    if chave[1] <= 0:
        return None
    if cache_atual.get("chave") == chave:
        cache_atual["expira"] = agora + _TTL_CACHE_EMBEDDINGS_RAG
        return cache_atual
    try:
        linhas = (
            db.query(
                ConsultaRagTrecho.id_trecho,
                ConsultaRagTrecho.origem_tipo,
                ConsultaRagTrecho.origem_id,
                ConsultaRagTrecho.embedding_json,
            )
            .filter(
                ConsultaRagTrecho.embedding_modelo == EMBEDDING_MODELO,
                ConsultaRagTrecho.embedding_json.isnot(None),
            )
            .all()
        )
    except Exception:  # pragma: no cover
        return None
    np = _obter_numpy()
    ids: list[int] = []
    tipos: list[str] = []
    origens: list[int] = []
    vetores: list[Any] = []
    for id_trecho, origem_tipo, origem_id, payload in linhas:
        try:
            vetor = (
                _decodificar_embedding_numpy(payload, np)
                if np is not None
                else decodificar_embedding(payload)
            )
        except Exception:
            vetor = None
        if vetor is None:
            continue
        ids.append(int(id_trecho))
        tipos.append(str(origem_tipo))
        origens.append(int(origem_id))
        vetores.append(vetor)
    if not ids:
        return None
    if np is not None:
        matriz = np.vstack(vetores).astype(np.float32)
        vetores_lista = None
    else:  # pragma: no cover - fallback sem numpy
        matriz = None
        vetores_lista = vetores
    cache = {
        "chave": chave,
        "ids": ids,
        "tipos": tipos,
        "origens": origens,
        "indice": {id_trecho: i for i, id_trecho in enumerate(ids)},
        "matriz": matriz,
        "vetores": vetores_lista,
        "expira": agora + _TTL_CACHE_EMBEDDINGS_RAG,
    }
    _CACHE_EMBEDDINGS_RAG = cache
    return cache


def _termos_rag(q: Optional[str]) -> list[str]:
    termos = _termos_busca(q)
    return [termo for termo in termos if termo not in STOPWORDS_RAG]


def _prefixo_flexivel_rag(termo: str) -> Optional[str]:
    """Prefixo para casar flexões em português (recompor/recomposição...)."""
    if len(termo) >= 5 and not re.search(r"[.\-]", termo):
        return termo[: max(5, len(termo) - 3)]
    return None


def _formas_termo_rag(termo: str) -> list[str]:
    formas: list[str] = []
    for variante in _variantes_busca(termo):
        # O prefixo flexível já é um LIKE parcial e cobre a forma exata;
        # incluir as duas gera condições redundantes na consulta SQL.
        prefixo = _prefixo_flexivel_rag(variante)
        candidato = prefixo or variante
        if candidato and candidato not in formas:
            formas.append(candidato)
    return formas


def _construir_mapa_acentos_rag() -> dict[int, str]:
    mapa: dict[int, str] = {}
    for inicio, fim in ((0x00C0, 0x0250), (0x1E00, 0x1F00)):
        for codigo in range(inicio, fim):
            caractere = chr(codigo)
            base = "".join(
                parte
                for parte in unicodedata.normalize("NFKD", caractere)
                if not unicodedata.combining(parte)
            )
            if base != caractere:
                mapa[codigo] = base
    return mapa


_MAPA_ACENTOS_RAG = _construir_mapa_acentos_rag()


def _normalizar_com_travessao(texto: Optional[str]) -> str:
    if not texto:
        return ""
    normalizado = (
        texto.translate(_MAPA_ACENTOS_RAG)
        .lower()
        .replace("–", "-")
        .replace("—", "-")
        .replace("−", "-")
    )
    if not normalizado.isascii():
        normalizado = "".join(
            caractere
            for caractere in unicodedata.normalize("NFKD", normalizado)
            if not unicodedata.combining(caractere)
        )
    return " ".join(normalizado.split())


def _compilar_padroes_termo_rag(termo: str) -> list[re.Pattern]:
    padroes: list[re.Pattern] = []
    for variante in _variantes_busca(termo):
        if "." in variante or "-" in variante:
            padroes.append(re.compile(re.escape(variante)))
        else:
            prefixo = _prefixo_flexivel_rag(variante)
            if prefixo:
                padroes.append(
                    re.compile(r"(?<![a-z0-9])" + re.escape(prefixo))
                )
            else:
                padroes.append(
                    re.compile(
                        r"(?<![a-z0-9])"
                        + re.escape(variante)
                        + r"(?![a-z0-9])"
                    )
                )
    return padroes


def _compilar_padroes_rag(
    termos: list[str],
) -> list[tuple[str, list[re.Pattern]]]:
    return [(termo, _compilar_padroes_termo_rag(termo)) for termo in termos]


def _ocorrencias_padroes_rag(
    padroes: list[re.Pattern], texto_norm: str
) -> int:
    if not texto_norm:
        return 0
    return max(
        (len(padrao.findall(texto_norm)) for padrao in padroes),
        default=0,
    )


def _pontuar_lexical_rag(
    conteudo: str,
    termos: list[str],
    titulo: Optional[str] = None,
    referencia: Optional[str] = None,
    codigo: Optional[str] = None,
    consulta: Optional[str] = None,
    padroes: Optional[list[tuple[str, list[re.Pattern]]]] = None,
) -> tuple[float, float, int]:
    """Pontua um trecho pela busca lexical.

    Retorna ``(score_lexical_normalizado, pontuacao_bruta, termos_casados)``.
    """
    if not termos:
        return 0.0, 0.0, 0
    if padroes is None:
        padroes = _compilar_padroes_rag(termos)
    texto_norm = _normalizar_com_travessao(conteudo)
    meta_norm = _normalizar_com_travessao(
        " ".join(parte for parte in (titulo, referencia, codigo) if parte)
    )

    pontuacao_termos = 0.0
    casados = 0
    for _termo, padroes_termo in padroes:
        ocorrencias = _ocorrencias_padroes_rag(padroes_termo, texto_norm)
        if ocorrencias <= 0:
            continue
        casados += 1
        no_metadado = (
            _ocorrencias_padroes_rag(padroes_termo, meta_norm) > 0
        )
        pontuacao_termos += (
            1.0 + min(ocorrencias, 4) * 0.35 + (1.2 if no_metadado else 0.0)
        )

    bonus_codigo = 0.0
    codigo_norm = normalizar_texto(codigo).strip()
    consulta_norm = _normalizar_com_travessao(consulta).strip(
        " .,;:!?()[]{}\"'"
    )
    if codigo_norm:
        if consulta_norm == codigo_norm or (
            len(codigo_norm) >= 5 and codigo_norm in consulta_norm
        ):
            bonus_codigo = 4.0
        else:
            for termo in termos:
                for variante in _variantes_busca(termo):
                    if variante == codigo_norm:
                        bonus_codigo = max(bonus_codigo, 2.5)

    cobertura = casados / len(termos)
    bruto = pontuacao_termos * (0.4 + 0.6 * cobertura) + bonus_codigo
    esperado = max(1.0, len(termos) * 3.6)
    normalizado = min(1.0, bruto / esperado)
    return float(normalizado), float(bruto), casados


def _texto_casa_termos_rag(
    texto: Optional[str],
    termos: list[str],
    padroes: Optional[list[tuple[str, list[re.Pattern]]]] = None,
) -> bool:
    norm = _normalizar_com_travessao(texto)
    if not norm:
        return False
    if padroes is None:
        padroes = _compilar_padroes_rag(termos)
    return any(
        any(padrao.search(norm) for padrao in padroes_termo)
        for _termo, padroes_termo in padroes
    )


def _metadados_rag(
    db: Session,
    categoria: Optional[str] = None,
    tema: Optional[str] = None,
    id_subestacao: Optional[int] = None,
) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
    docs_query = (
        db.query(ConsultaDocumento)
        .options(
            load_only(
                ConsultaDocumento.id_documento,
                ConsultaDocumento.codigo,
                ConsultaDocumento.titulo,
                ConsultaDocumento.categoria,
                ConsultaDocumento.tema,
                ConsultaDocumento.revisao,
                ConsultaDocumento.orgao_emissor,
                ConsultaDocumento.arquivo_caminho,
                ConsultaDocumento.arquivo_nome_armazenado,
                ConsultaDocumento.url_externa,
            ),
            joinedload(ConsultaDocumento.instalacoes),
        )
        .filter(ConsultaDocumento.status == "PUBLICADO")
    )
    guias_query = (
        db.query(ConsultaGuia)
        .options(
            load_only(
                ConsultaGuia.id_guia,
                ConsultaGuia.titulo,
                ConsultaGuia.tema,
                ConsultaGuia.link_documento_oficial,
            ),
            joinedload(ConsultaGuia.instalacoes),
            noload(ConsultaGuia.documentos_referencia),
        )
        .filter(ConsultaGuia.status == "APROVADO")
    )
    if tema and tema.strip():
        tema_limpo = tema.strip()
        docs_query = docs_query.filter(ConsultaDocumento.tema == tema_limpo)
        guias_query = guias_query.filter(ConsultaGuia.tema == tema_limpo)
    if id_subestacao:
        docs_query = docs_query.filter(
            ConsultaDocumento.instalacoes.any(
                Subestacao.id_subestacao == int(id_subestacao)
            )
        )
        guias_query = guias_query.filter(
            ConsultaGuia.instalacoes.any(
                Subestacao.id_subestacao == int(id_subestacao)
            )
        )
    if categoria and categoria.strip():
        cat = categoria.strip().upper()
        docs_query = docs_query.filter(ConsultaDocumento.categoria == cat)
        if cat != "GUIA_CONSULTA_RAPIDA":
            guias_query = guias_query.filter(ConsultaGuia.id_guia == -1)

    metas_docs: dict[int, dict[str, Any]] = {}
    for doc in docs_query.all():
        metas_docs[doc.id_documento] = {
            "origem_tipo": "DOCUMENTO",
            "origem_id": doc.id_documento,
            "codigo": doc.codigo,
            "referencia": f"{doc.codigo} — {doc.titulo}",
            "titulo": doc.titulo,
            "categoria": doc.categoria,
            "categoria_label": catalogo.CATEGORIAS_LABEL.get(
                doc.categoria, doc.categoria
            ),
            "tema": doc.tema,
            "tema_label": (
                catalogo.TEMAS_LABEL.get(doc.tema) if doc.tema else None
            ),
            "revisao": doc.revisao,
            "orgao_emissor": doc.orgao_emissor,
            "tem_arquivo": bool(caminho_arquivo_documento(doc)),
            "url_externa": doc.url_externa,
            "link_documento_oficial": None,
            "instalacoes": sorted(
                inst.nome for inst in (doc.instalacoes or [])
            ),
        }

    metas_guias: dict[int, dict[str, Any]] = {}
    for guia in guias_query.all():
        metas_guias[guia.id_guia] = {
            "origem_tipo": "GUIA",
            "origem_id": guia.id_guia,
            "codigo": None,
            "referencia": f"GUIA — {guia.titulo}",
            "titulo": guia.titulo,
            "categoria": "GUIA_CONSULTA_RAPIDA",
            "categoria_label": catalogo.CATEGORIAS_LABEL.get(
                "GUIA_CONSULTA_RAPIDA", "Guias de consulta rápida"
            ),
            "tema": guia.tema,
            "tema_label": (
                catalogo.TEMAS_LABEL.get(guia.tema) if guia.tema else None
            ),
            "revisao": None,
            "orgao_emissor": "Guia interno de consulta operacional",
            "tem_arquivo": False,
            "url_externa": None,
            "link_documento_oficial": guia.link_documento_oficial,
            "instalacoes": sorted(
                inst.nome for inst in (guia.instalacoes or [])
            ),
        }
    return metas_docs, metas_guias


def _remover_trechos(db: Session, origem_tipo: str, origem_id: int):
    db.query(ConsultaRagTrecho).filter(
        ConsultaRagTrecho.origem_tipo == origem_tipo,
        ConsultaRagTrecho.origem_id == origem_id,
    ).delete(synchronize_session=False)
    invalidar_cache_embeddings_rag()


def atualizar_trechos_documento(db: Session, doc: ConsultaDocumento):
    _remover_trechos(db, "DOCUMENTO", doc.id_documento)
    if not bool(doc.permite_rag):
        return
    texto = (doc.conteudo_rag or "").strip() or (doc.descricao or "").strip()
    paginas = _paginas_documento(doc)
    if paginas is not None:
        blocos = gerar_trechos_paginados(paginas)
    elif texto:
        blocos = [(trecho, None, None) for trecho in gerar_trechos(texto)]
    else:
        blocos = []
    if not blocos:
        return
    referencia = f"{doc.codigo} — {doc.titulo}"
    for ordem, (trecho, pagina_inicio, pagina_fim) in enumerate(blocos):
        db.add(
            ConsultaRagTrecho(
                origem_tipo="DOCUMENTO",
                origem_id=doc.id_documento,
                ordem=ordem,
                referencia=referencia,
                titulo=doc.titulo,
                pagina_inicio=pagina_inicio,
                pagina_fim=pagina_fim,
                conteudo=trecho,
                embedding_json=gerar_embedding_json(trecho),
                embedding_modelo=EMBEDDING_MODELO,
            )
        )


def _texto_guia(guia: ConsultaGuia) -> str:
    instalacoes = ", ".join(sorted(i.nome for i in (guia.instalacoes or [])))
    documentos = ", ".join(
        f"{doc.codigo} — {doc.titulo}" for doc in (guia.documentos_referencia or [])
    )
    partes = [
        guia.titulo,
        f"Tema: {catalogo.TEMAS_LABEL.get(guia.tema, guia.tema or '')}" if guia.tema else "",
        f"Descrição do procedimento: {guia.descricao}" if guia.descricao else "",
        f"Situação operacional: {guia.situacao_operacional}"
        if guia.situacao_operacional
        else "",
        f"Instalações envolvidas: {instalacoes}" if instalacoes else "",
        f"Documentos de referência: {documentos}" if documentos else "",
        f"Informações principais: {guia.informacoes_principais}"
        if guia.informacoes_principais
        else "",
        f"Referências de páginas e itens: {guia.referencias_paginas}"
        if guia.referencias_paginas
        else "",
        f"Restrições e observações: {guia.restricoes_observacoes}"
        if guia.restricoes_observacoes
        else "",
    ]
    return "\n\n".join(parte for parte in partes if parte)


def atualizar_trechos_guia(db: Session, guia: ConsultaGuia):
    _remover_trechos(db, "GUIA", guia.id_guia)
    referencia = f"GUIA — {guia.titulo}"
    for ordem, trecho in enumerate(gerar_trechos(_texto_guia(guia))):
        db.add(
            ConsultaRagTrecho(
                origem_tipo="GUIA",
                origem_id=guia.id_guia,
                ordem=ordem,
                referencia=referencia,
                titulo=guia.titulo,
                conteudo=trecho,
                embedding_json=gerar_embedding_json(trecho),
                embedding_modelo=EMBEDDING_MODELO,
            )
        )


def _mensagem_sem_evidencia_rag(motivo: Optional[str] = None) -> str:
    base = (
        "Nenhum trecho com evidência suficiente foi encontrado nos documentos "
        "publicados e guias aprovados para esta consulta."
    )
    if motivo:
        return f"{motivo} {base}"
    return (
        f"{base} Tente termos mais específicos, um código documental ou ajuste "
        "os filtros aplicados."
    )


def buscar_trechos_rag(
    db: Session,
    usuario: Optional[Usuario],
    q: str,
    limite: int = 10,
    categoria: Optional[str] = None,
    tema: Optional[str] = None,
    id_subestacao: Optional[int] = None,
) -> schemas.RagBuscaResponse:
    consulta = (q or "").strip()
    limite_seguro = max(1, min(int(limite or 10), 50))
    termos = _termos_rag(consulta)
    if not termos:
        return schemas.RagBuscaResponse(
            consulta=consulta,
            total=0,
            trechos=[],
            mensagem=_mensagem_sem_evidencia_rag(
                "Informe uma pergunta ou termos de busca mais específicos."
            ),
        )

    metas_docs, metas_guias = _metadados_rag(
        db, categoria=categoria, tema=tema, id_subestacao=id_subestacao
    )
    condicoes_origem = []
    if metas_docs:
        condicoes_origem.append(
            and_(
                ConsultaRagTrecho.origem_tipo == "DOCUMENTO",
                ConsultaRagTrecho.origem_id.in_(list(metas_docs)),
            )
        )
    if metas_guias:
        condicoes_origem.append(
            and_(
                ConsultaRagTrecho.origem_tipo == "GUIA",
                ConsultaRagTrecho.origem_id.in_(list(metas_guias)),
            )
        )
    if not condicoes_origem:
        return schemas.RagBuscaResponse(
            consulta=consulta,
            total=0,
            trechos=[],
            mensagem=_mensagem_sem_evidencia_rag(
                "Não há documentos publicados ou guias aprovados com os filtros informados."
            ),
        )
    condicao_origem = or_(*condicoes_origem)

    # 1) Candidatos lexicais (conteúdo dos trechos + metadados da origem) em
    # uma única consulta ordenada pela quantidade de termos encontrados.
    padroes_termos = _compilar_padroes_rag(termos)
    condicoes_por_termo = []
    for termo in termos:
        formas_termo = _formas_termo_rag(termo)
        condicoes_por_termo.append(
            or_(
                *[
                    _like_rag(ConsultaRagTrecho.conteudo, forma)
                    for forma in formas_termo
                ]
            )
        )
    origens_meta: list[tuple[str, int]] = []
    for id_doc, meta in metas_docs.items():
        texto_meta = " ".join(
            [
                str(meta.get("codigo") or ""),
                str(meta.get("titulo") or ""),
                str(meta.get("tema_label") or ""),
                " ".join(meta.get("instalacoes") or []),
            ]
        )
        if _texto_casa_termos_rag(texto_meta, termos, padroes_termos):
            origens_meta.append(("DOCUMENTO", id_doc))
    for id_guia, meta in metas_guias.items():
        texto_meta = " ".join(
            [
                str(meta.get("titulo") or ""),
                str(meta.get("tema_label") or ""),
                " ".join(meta.get("instalacoes") or []),
            ]
        )
        if _texto_casa_termos_rag(texto_meta, termos, padroes_termos):
            origens_meta.append(("GUIA", id_guia))
    lex_ids: set[int] = set()
    if condicoes_por_termo:
        try:
            expressao_score = None
            for condicao in condicoes_por_termo:
                parte = case((condicao, 1), else_=0)
                expressao_score = (
                    parte if expressao_score is None else expressao_score + parte
                )
            condicoes_candidato = list(condicoes_por_termo)
            if origens_meta:
                condicao_meta = or_(
                    *[
                        and_(
                            ConsultaRagTrecho.origem_tipo == tipo,
                            ConsultaRagTrecho.origem_id == origem_id,
                        )
                        for tipo, origem_id in origens_meta
                    ]
                )
                condicoes_candidato.append(condicao_meta)
                expressao_score = expressao_score + case(
                    (condicao_meta, 1), else_=0
                )
            linhas_lex = (
                db.query(ConsultaRagTrecho.id_trecho)
                .filter(condicao_origem, or_(*condicoes_candidato))
                .order_by(
                    expressao_score.desc(), ConsultaRagTrecho.id_trecho.asc()
                )
                .limit(_LIMITE_CANDIDATOS_LEXICOS_RAG)
                .all()
            )
            lex_ids = {int(linha[0]) for linha in linhas_lex}
        except Exception:  # pragma: no cover
            lex_ids = set()

    # 2) Candidatos e pontuações semânticas (cosseno dos embeddings locais).
    cache = _carregar_cache_embeddings(db)
    vetor_query = gerar_vetor_embedding(consulta)
    sem_por_id: dict[int, float] = {}
    top_semanticos: list[int] = []
    modo = "lexical"
    if cache is not None and any(valor != 0 for valor in vetor_query):
        modo = "hibrido_lexical_semantico"
        ids_cache = cache["ids"]
        tipos_cache = cache["tipos"]
        origens_cache = cache["origens"]
        try:
            if cache.get("matriz") is not None:
                np = _obter_numpy()
                matriz = cache["matriz"]
                q_vetor = np.asarray(vetor_query, dtype=np.float32)
                pontuacoes = matriz @ q_vetor
                permitidos = np.asarray(
                    [
                        (
                            tipo == "DOCUMENTO" and origem in metas_docs
                        )
                        or (tipo == "GUIA" and origem in metas_guias)
                        for tipo, origem in zip(tipos_cache, origens_cache)
                    ],
                    dtype=bool,
                )
                indices = np.nonzero(permitidos)[0]
                if indices.size:
                    pontuacoes_validas = pontuacoes[indices]
                    ordem_sem = indices[
                        np.argsort(-pontuacoes_validas)
                    ]
                    for indice_bruto in ordem_sem[: max(limite_seguro * 6, 60)]:
                        indice = int(indice_bruto)
                        id_trecho = int(ids_cache[indice])
                        valor = float(pontuacoes[indice])
                        sem_por_id[id_trecho] = valor
                    top_semanticos = [
                        int(ids_cache[int(indice_bruto)])
                        for indice_bruto in ordem_sem[: max(limite_seguro * 4, 40)]
                        if float(pontuacoes[int(indice_bruto)])
                        >= LIMIAR_SEMANTICO_RAG
                    ]
                indice_por_id = cache["indice"]

                def sem_de(id_trecho: int) -> float:
                    indice = indice_por_id.get(id_trecho)
                    if indice is None:
                        return 0.0
                    return float(pontuacoes[indice])
            else:  # pragma: no cover - fallback sem numpy
                vetores = cache["vetores"] or []
                pontuacoes_dict: dict[int, float] = {}
                for id_trecho, tipo, origem, vetor in zip(
                    ids_cache, tipos_cache, origens_cache, vetores
                ):
                    if (tipo == "DOCUMENTO" and origem not in metas_docs) or (
                        tipo == "GUIA" and origem not in metas_guias
                    ):
                        continue
                    pontuacoes_dict[id_trecho] = similaridade_cosseno(
                        vetor_query, vetor
                    )
                ordenados = sorted(
                    pontuacoes_dict.items(), key=lambda item: item[1], reverse=True
                )
                sem_por_id = dict(
                    ordenados[: max(limite_seguro * 6, 60)]
                )
                top_semanticos = [
                    id_trecho
                    for id_trecho, valor in ordenados[
                        : max(limite_seguro * 4, 40)
                    ]
                    if valor >= LIMIAR_SEMANTICO_RAG
                ]

                def sem_de(id_trecho: int) -> float:
                    return float(sem_por_id.get(id_trecho, 0.0))
        except Exception:  # pragma: no cover - degrada para lexical
            modo = "lexical"
            sem_por_id = {}
            top_semanticos = []

            def sem_de(_id_trecho: int) -> float:
                return 0.0
    else:

        def sem_de(_id_trecho: int) -> float:
            return 0.0

    ids_candidatos = set(lex_ids) | set(top_semanticos)
    if not ids_candidatos:
        return schemas.RagBuscaResponse(
            consulta=consulta,
            total=0,
            trechos=[],
            modo=modo,
            mensagem=_mensagem_sem_evidencia_rag(),
        )

    trechos = (
        db.query(ConsultaRagTrecho)
        .filter(ConsultaRagTrecho.id_trecho.in_(list(ids_candidatos)))
        .all()
    )

    pontuados: list[dict[str, Any]] = []
    for trecho in trechos:
        if trecho.origem_tipo == "DOCUMENTO":
            meta = metas_docs.get(int(trecho.origem_id))
        else:
            meta = metas_guias.get(int(trecho.origem_id))
        if meta is None:
            continue
        lex_norm, _lex_bruto, casados = _pontuar_lexical_rag(
            trecho.conteudo,
            termos,
            titulo=meta.get("titulo"),
            referencia=meta.get("referencia"),
            codigo=meta.get("codigo"),
            consulta=consulta,
            padroes=padroes_termos,
        )
        sem_bruto = max(0.0, float(sem_de(int(trecho.id_trecho))))
        if casados == 0 and sem_bruto < LIMIAR_SEMANTICO_RAG:
            continue
        if casados > 0:
            score = (
                _PESO_LEXICAL_RAG * lex_norm
                + _PESO_SEMANTICO_RAG
                * min(1.0, sem_bruto * _ESCALA_SEMANTICA_RAG)
            )
        else:
            score = _PESO_SOMENTE_SEMANTICO_RAG * min(
                1.0, sem_bruto * _ESCALA_SEMANTICA_RAG
            )
        if float(score) < _SCORE_MINIMO_RAG:
            continue
        pontuados.append(
            {
                "trecho": trecho,
                "meta": meta,
                "score": float(score),
                "score_lexical": float(lex_norm),
                "score_semantico": float(sem_bruto),
            }
        )

    if not pontuados:
        return schemas.RagBuscaResponse(
            consulta=consulta,
            total=0,
            trechos=[],
            modo=modo,
            mensagem=_mensagem_sem_evidencia_rag(),
        )

    # Ordena por relevância e limita a concentração em uma única origem.
    pontuados.sort(
        key=lambda item: (
            item["score"],
            item["score_lexical"],
            item["score_semantico"],
        ),
        reverse=True,
    )
    total = len(pontuados)
    max_por_origem = max(3, limite_seguro // 2)
    selecionados: list[dict[str, Any]] = []
    contagem_origem: Counter = Counter()
    restantes: list[dict[str, Any]] = []
    for item in pontuados:
        chave = (
            item["trecho"].origem_tipo,
            int(item["trecho"].origem_id),
        )
        if (
            contagem_origem[chave] < max_por_origem
            and len(selecionados) < limite_seguro
        ):
            selecionados.append(item)
            contagem_origem[chave] += 1
        else:
            restantes.append(item)
    if len(selecionados) < limite_seguro:
        for item in restantes:
            if len(selecionados) >= limite_seguro:
                break
            selecionados.append(item)
        selecionados.sort(
            key=lambda item: (
                item["score"],
                item["score_lexical"],
                item["score_semantico"],
            ),
            reverse=True,
        )

    resposta_trechos = [
        schemas.RagTrechoResponse(
            origem_tipo=item["trecho"].origem_tipo,
            origem_id=int(item["trecho"].origem_id),
            codigo=item["meta"].get("codigo"),
            referencia=(
                item["trecho"].referencia or item["meta"].get("referencia")
            ),
            titulo=item["trecho"].titulo or item["meta"].get("titulo"),
            categoria=item["meta"].get("categoria"),
            categoria_label=item["meta"].get("categoria_label"),
            tema=item["meta"].get("tema"),
            tema_label=item["meta"].get("tema_label"),
            revisao=item["meta"].get("revisao"),
            orgao_emissor=item["meta"].get("orgao_emissor"),
            pagina_inicio=item["trecho"].pagina_inicio,
            pagina_fim=item["trecho"].pagina_fim,
            conteudo=item["trecho"].conteudo,
            score=round(item["score"], 4),
            score_lexical=round(item["score_lexical"], 4),
            score_semantico=round(item["score_semantico"], 4),
            tem_arquivo=bool(item["meta"].get("tem_arquivo")),
            url_externa=item["meta"].get("url_externa"),
            link_documento_oficial=item["meta"].get("link_documento_oficial"),
            instalacoes=list(item["meta"].get("instalacoes") or []),
        )
        for item in selecionados
    ]
    return schemas.RagBuscaResponse(
        consulta=consulta,
        total=total,
        modo=modo,
        trechos=resposta_trechos,
    )


# ---------------------------------------------------------------------------
# Upload de arquivos
# ---------------------------------------------------------------------------

def salvar_arquivo_pdf(
    conteudo: bytes, nome_original: str
) -> tuple[str, Path, int]:
    nome_seguro = Path(nome_original or "documento.pdf").name
    if not nome_seguro.lower().endswith(".pdf"):
        raise HTTPException(400, "Envie um arquivo PDF.")
    if not conteudo:
        raise HTTPException(400, "O arquivo enviado está vazio.")
    if len(conteudo) > TAMANHO_MAXIMO_ARQUIVO:
        raise HTTPException(413, "Arquivo maior que o limite de 60 MB.")
    PASTA_UPLOADS.mkdir(parents=True, exist_ok=True)
    nome_armazenado = f"{uuid4().hex}.pdf"
    destino = PASTA_UPLOADS / nome_armazenado
    destino.write_bytes(conteudo)
    return nome_seguro, destino, len(conteudo)


def caminho_arquivo_documento(doc: ConsultaDocumento) -> Optional[Path]:
    if doc.arquivo_caminho:
        caminho = Path(doc.arquivo_caminho)
        if caminho.is_file():
            return caminho
    if doc.arquivo_nome_armazenado:
        alternativo = PASTA_UPLOADS / Path(doc.arquivo_nome_armazenado).name
        if alternativo.is_file():
            return alternativo
    return None


def remover_arquivo_documento(doc: ConsultaDocumento):
    caminho = caminho_arquivo_documento(doc)
    if caminho:
        try:
            caminho.unlink(missing_ok=True)
        except OSError:
            pass


def _limpar_arquivo_campos(doc: ConsultaDocumento):
    doc.arquivo_nome_original = None
    doc.arquivo_nome_armazenado = None
    doc.arquivo_caminho = None
    doc.arquivo_tamanho = None
    doc.arquivo_mime = None


# ---------------------------------------------------------------------------
# Documentos - CRUD / aprovação / revisões
# ---------------------------------------------------------------------------

def _validar_catalogo(valor: Optional[str], validador, padrao: Optional[str] = None):
    try:
        if valor is None or str(valor).strip() == "":
            return padrao
        return validador(valor)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _resolver_instalacoes(db: Session, ids: list[int]) -> list[Subestacao]:
    if not ids:
        return []
    instalacoes = (
        db.query(Subestacao).filter(Subestacao.id_subestacao.in_(ids)).all()
    )
    if len({i.id_subestacao for i in instalacoes}) != len(ids):
        raise HTTPException(400, "Uma ou mais instalações informadas não existem.")
    return instalacoes


def _carregar_documento(db: Session, id_documento: int) -> ConsultaDocumento:
    doc = (
        db.query(ConsultaDocumento)
        .options(selectinload(ConsultaDocumento.instalacoes))
        .filter(ConsultaDocumento.id_documento == id_documento)
        .first()
    )
    if not doc:
        raise HTTPException(404, "Documento não encontrado.")
    return doc


def obter_documento(
    db: Session, usuario: Optional[Usuario], id_documento: int
) -> schemas.DocumentoResponse:
    doc = _carregar_documento(db, id_documento)
    if not usuario_gerencia(usuario) and doc.status != "PUBLICADO":
        raise HTTPException(404, "Documento não encontrado.")
    nomes = nomes_usuarios(
        db, [doc.criado_por, doc.atualizado_por, doc.aprovado_por]
    )
    return serializar_documento(doc, nomes, incluir_conteudo_rag=True)


def _registrar_revisao(
    db: Session,
    doc: ConsultaDocumento,
    usuario: Optional[Usuario],
    acao: str,
    observacao: Optional[str] = None,
):
    db.add(
        ConsultaDocumentoRevisao(
            id_documento=doc.id_documento,
            acao=acao,
            observacao=observacao,
            revisao=doc.revisao,
            titulo=doc.titulo,
            categoria=doc.categoria,
            orgao_emissor=doc.orgao_emissor,
            data_publicacao=doc.data_publicacao,
            vigencia_inicio=doc.vigencia_inicio,
            vigencia_fim=doc.vigencia_fim,
            situacao=doc.situacao,
            status=doc.status,
            tema=doc.tema,
            descricao=doc.descricao,
            palavras_chave=doc.palavras_chave,
            url_externa=doc.url_externa,
            arquivo_nome_original=doc.arquivo_nome_original,
            snapshot_json=json.dumps(
                _snapshot_documento(doc), ensure_ascii=False, default=str
            ),
            alterado_por=getattr(usuario, "id", None),
        )
    )


def _aplicar_campos_documento(
    db: Session,
    doc: ConsultaDocumento,
    dados: dict[str, Any],
    criacao: bool = False,
):
    if criacao:
        for campo in ("codigo", "titulo", "categoria"):
            if not str(dados.get(campo) or "").strip():
                raise HTTPException(400, f"Informe o campo obrigatório '{campo}'.")

    if "codigo" in dados:
        codigo = str(dados.get("codigo") or "").strip()
        if not codigo:
            raise HTTPException(400, "Informe o código do documento.")
        doc.codigo = codigo
    if "titulo" in dados:
        titulo = str(dados.get("titulo") or "").strip()
        if not titulo:
            raise HTTPException(400, "Informe o título do documento.")
        doc.titulo = titulo
    if "categoria" in dados:
        doc.categoria = _validar_catalogo(
            dados.get("categoria"), catalogo.validar_categoria
        )
    if "orgao_emissor" in dados:
        doc.orgao_emissor = (dados.get("orgao_emissor") or "").strip() or None
    if "revisao" in dados:
        doc.revisao = (str(dados.get("revisao")) if dados.get("revisao") is not None else "").strip() or None
    if "data_publicacao" in dados:
        doc.data_publicacao = parse_data(dados.get("data_publicacao"), "data de publicação")
    if "vigencia_inicio" in dados:
        doc.vigencia_inicio = parse_data(dados.get("vigencia_inicio"), "vigência inicial")
    if "vigencia_fim" in dados:
        doc.vigencia_fim = parse_data(dados.get("vigencia_fim"), "vigência final")
    if "situacao" in dados:
        doc.situacao = _validar_catalogo(
            dados.get("situacao"), catalogo.validar_situacao, "VIGENTE"
        )
    if "status" in dados:
        doc.status = _validar_catalogo(
            dados.get("status"), catalogo.validar_status_documento, "RASCUNHO"
        )
    if "tema" in dados:
        doc.tema = _validar_catalogo(dados.get("tema"), catalogo.validar_tema)
    if "descricao" in dados:
        doc.descricao = (dados.get("descricao") or "").strip() or None
    if "palavras_chave" in dados:
        palavras = parse_palavras_chave(dados.get("palavras_chave"))
        doc.palavras_chave = ", ".join(palavras) if palavras else None
    if "url_externa" in dados:
        url = (dados.get("url_externa") or "").strip()
        doc.url_externa = url or None
    if "conteudo_rag" in dados:
        doc.conteudo_rag = (dados.get("conteudo_rag") or "").strip() or None
    if "permite_rag" in dados:
        doc.permite_rag = bool(dados.get("permite_rag"))

    if doc.vigencia_inicio and doc.vigencia_fim and doc.vigencia_fim < doc.vigencia_inicio:
        raise HTTPException(400, "A vigência final não pode ser anterior à inicial.")

    if "instalacoes_ids" in dados:
        ids = parse_ids(dados.get("instalacoes_ids"))
        doc.instalacoes = _resolver_instalacoes(db, ids)


def criar_documento(
    db: Session,
    usuario: Usuario,
    dados: dict[str, Any],
    arquivo: Optional[tuple[bytes, str, str]] = None,
) -> schemas.DocumentoResponse:
    doc = ConsultaDocumento(
        situacao="VIGENTE",
        status="RASCUNHO",
        permite_rag=True,
        criado_por=usuario.id,
        atualizado_por=usuario.id,
    )
    _aplicar_campos_documento(db, doc, dados, criacao=True)
    existente = (
        db.query(ConsultaDocumento)
        .filter(ConsultaDocumento.codigo == doc.codigo)
        .first()
    )
    if existente:
        raise HTTPException(409, f"Já existe um documento com o código '{doc.codigo}'.")

    novo_arquivo: Optional[Path] = None
    if arquivo is not None:
        conteudo, nome_original, mime = arquivo
        nome_seguro, destino, tamanho = salvar_arquivo_pdf(conteudo, nome_original)
        novo_arquivo = destino
        doc.arquivo_nome_original = nome_seguro
        doc.arquivo_nome_armazenado = destino.name
        doc.arquivo_caminho = str(destino)
        doc.arquivo_tamanho = tamanho
        doc.arquivo_mime = mime or "application/pdf"

    if doc.status == "PUBLICADO":
        doc.aprovado_por = usuario.id
        doc.aprovado_em = _agora()

    db.add(doc)
    try:
        db.flush()
        _registrar_revisao(db, doc, usuario, "CRIACAO", "Documento cadastrado")
        atualizar_trechos_documento(db, doc)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if novo_arquivo:
            novo_arquivo.unlink(missing_ok=True)
        raise HTTPException(409, "Já existe um documento com este código.") from exc
    except Exception:
        db.rollback()
        if novo_arquivo:
            novo_arquivo.unlink(missing_ok=True)
        raise
    db.refresh(doc)
    return obter_documento(db, usuario, doc.id_documento)


def _documento_para_gerenciar(
    db: Session, usuario: Usuario, id_documento: int
) -> ConsultaDocumento:
    if not usuario_gerencia(usuario):
        raise HTTPException(403, "Permissão insuficiente")
    return _carregar_documento(db, id_documento)


def atualizar_documento(
    db: Session,
    usuario: Usuario,
    id_documento: int,
    dados: dict[str, Any],
    arquivo: Optional[tuple[bytes, str, str]] = None,
    remover_arquivo: bool = False,
) -> schemas.DocumentoResponse:
    doc = _documento_para_gerenciar(db, usuario, id_documento)
    codigo_anterior = doc.codigo
    _aplicar_campos_documento(db, doc, dados)
    if doc.codigo != codigo_anterior:
        existente = (
            db.query(ConsultaDocumento)
            .filter(
                ConsultaDocumento.codigo == doc.codigo,
                ConsultaDocumento.id_documento != doc.id_documento,
            )
            .first()
        )
        if existente:
            raise HTTPException(409, f"Já existe um documento com o código '{doc.codigo}'.")

    doc.atualizado_por = usuario.id
    antigo_arquivo = caminho_arquivo_documento(doc) if (arquivo or remover_arquivo) else None
    novo_arquivo: Optional[Path] = None

    if remover_arquivo and arquivo is None:
        _limpar_arquivo_campos(doc)
    if arquivo is not None:
        conteudo, nome_original, mime = arquivo
        nome_seguro, destino, tamanho = salvar_arquivo_pdf(conteudo, nome_original)
        novo_arquivo = destino
        doc.arquivo_nome_original = nome_seguro
        doc.arquivo_nome_armazenado = destino.name
        doc.arquivo_caminho = str(destino)
        doc.arquivo_tamanho = tamanho
        doc.arquivo_mime = mime or "application/pdf"

    if doc.status == "PUBLICADO" and not doc.aprovado_por:
        doc.aprovado_por = usuario.id
        doc.aprovado_em = _agora()

    try:
        db.flush()
        _registrar_revisao(db, doc, usuario, "EDICAO", "Documento atualizado")
        atualizar_trechos_documento(db, doc)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if novo_arquivo:
            novo_arquivo.unlink(missing_ok=True)
        raise HTTPException(409, "Já existe um documento com este código.") from exc
    except Exception:
        db.rollback()
        if novo_arquivo:
            novo_arquivo.unlink(missing_ok=True)
        raise

    if antigo_arquivo and antigo_arquivo != novo_arquivo:
        try:
            antigo_arquivo.unlink(missing_ok=True)
        except OSError:
            pass
    db.refresh(doc)
    return obter_documento(db, usuario, doc.id_documento)


def excluir_documento(db: Session, usuario: Usuario, id_documento: int) -> None:
    if not usuario_pode_excluir(usuario):
        raise HTTPException(403, "Permissão insuficiente")
    doc = _carregar_documento(db, id_documento)
    arquivo = caminho_arquivo_documento(doc)
    _remover_trechos(db, "DOCUMENTO", doc.id_documento)
    db.query(consulta_guia_documento).filter(
        consulta_guia_documento.c.id_documento == id_documento
    ).delete(synchronize_session=False)
    db.delete(doc)
    db.commit()
    if arquivo:
        try:
            arquivo.unlink(missing_ok=True)
        except OSError:
            pass


def aprovar_documento(
    db: Session, usuario: Usuario, id_documento: int
) -> schemas.DocumentoResponse:
    doc = _documento_para_gerenciar(db, usuario, id_documento)
    doc.status = "PUBLICADO"
    if not doc.situacao or doc.situacao == "EM_REVISAO":
        doc.situacao = "VIGENTE"
    doc.aprovado_por = usuario.id
    doc.aprovado_em = _agora()
    doc.atualizado_por = usuario.id
    try:
        db.flush()
        _registrar_revisao(
            db, doc, usuario, "APROVACAO", "Documento aprovado e publicado"
        )
        atualizar_trechos_documento(db, doc)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(doc)
    return obter_documento(db, usuario, doc.id_documento)


def alterar_status_documento(
    db: Session, usuario: Usuario, id_documento: int, status: str, situacao: Optional[str]
) -> schemas.DocumentoResponse:
    doc = _documento_para_gerenciar(db, usuario, id_documento)
    novo_status = _validar_catalogo(status, catalogo.validar_status_documento)
    doc.status = novo_status
    if situacao is not None and str(situacao).strip():
        doc.situacao = _validar_catalogo(situacao, catalogo.validar_situacao)
    if novo_status == "PUBLICADO":
        doc.aprovado_por = usuario.id
        doc.aprovado_em = _agora()
    doc.atualizado_por = usuario.id
    try:
        db.flush()
        _registrar_revisao(
            db, doc, usuario, "STATUS", f"Status alterado para {novo_status}"
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(doc)
    return obter_documento(db, usuario, doc.id_documento)


def listar_revisoes(
    db: Session, usuario: Usuario, id_documento: int
) -> list[schemas.DocumentoRevisaoResponse]:
    if not usuario_gerencia(usuario):
        raise HTTPException(403, "Permissão insuficiente")
    _carregar_documento(db, id_documento)
    revisoes = (
        db.query(ConsultaDocumentoRevisao)
        .filter(ConsultaDocumentoRevisao.id_documento == id_documento)
        .order_by(ConsultaDocumentoRevisao.id_revisao.desc())
        .all()
    )
    nomes = nomes_usuarios(db, [r.alterado_por for r in revisoes])
    return [serializar_revisao(r, nomes) for r in revisoes]


# ---------------------------------------------------------------------------
# Guias operacionais - CRUD / aprovação
# ---------------------------------------------------------------------------

def _carregar_guia(db: Session, id_guia: int) -> ConsultaGuia:
    guia = (
        db.query(ConsultaGuia)
        .options(
            selectinload(ConsultaGuia.instalacoes),
            selectinload(ConsultaGuia.documentos_referencia),
        )
        .filter(ConsultaGuia.id_guia == id_guia)
        .first()
    )
    if not guia:
        raise HTTPException(404, "Guia de consulta operacional não encontrado.")
    return guia


def obter_guia(
    db: Session, usuario: Optional[Usuario], id_guia: int
) -> schemas.GuiaResponse:
    guia = _carregar_guia(db, id_guia)
    if not usuario_gerencia(usuario) and guia.status != "APROVADO":
        raise HTTPException(404, "Guia de consulta operacional não encontrado.")
    nomes = nomes_usuarios(
        db, [guia.criado_por, guia.atualizado_por, guia.aprovado_por]
    )
    return serializar_guia(guia, nomes)


def _resolver_documentos(db: Session, ids: list[int]) -> list[ConsultaDocumento]:
    if not ids:
        return []
    documentos = (
        db.query(ConsultaDocumento)
        .options(selectinload(ConsultaDocumento.instalacoes))
        .filter(ConsultaDocumento.id_documento.in_(ids))
        .all()
    )
    if len({d.id_documento for d in documentos}) != len(ids):
        raise HTTPException(400, "Um ou mais documentos de referência não existem.")
    return documentos


def _aplicar_campos_guia(
    db: Session, guia: ConsultaGuia, dados: dict[str, Any], criacao: bool = False
):
    if criacao:
        if not str(dados.get("titulo") or "").strip():
            raise HTTPException(400, "Informe o título do guia.")
        if not str(dados.get("descricao") or "").strip():
            raise HTTPException(400, "Informe a descrição do procedimento.")
    if "titulo" in dados:
        titulo = str(dados.get("titulo") or "").strip()
        if not titulo:
            raise HTTPException(400, "Informe o título do guia.")
        guia.titulo = titulo
    if "tema" in dados:
        guia.tema = _validar_catalogo(dados.get("tema"), catalogo.validar_tema)
    if "descricao" in dados:
        descricao = str(dados.get("descricao") or "").strip()
        if not descricao:
            raise HTTPException(400, "Informe a descrição do procedimento.")
        guia.descricao = descricao
    for campo in (
        "situacao_operacional",
        "informacoes_principais",
        "referencias_paginas",
        "restricoes_observacoes",
    ):
        if campo in dados:
            valor = str(dados.get(campo) or "").strip()
            setattr(guia, campo, valor or None)
    if "link_documento_oficial" in dados:
        link = str(dados.get("link_documento_oficial") or "").strip()
        guia.link_documento_oficial = link or None
    if "palavras_chave" in dados:
        palavras = parse_palavras_chave(dados.get("palavras_chave"))
        guia.palavras_chave = ", ".join(palavras) if palavras else None
    if "status" in dados:
        guia.status = _validar_catalogo(
            dados.get("status"), catalogo.validar_status_guia, "RASCUNHO"
        )
    if "instalacoes_ids" in dados:
        ids = parse_ids(dados.get("instalacoes_ids"))
        guia.instalacoes = _resolver_instalacoes(db, ids)
    if "documentos_ids" in dados:
        ids = parse_ids(dados.get("documentos_ids"))
        guia.documentos_referencia = _resolver_documentos(db, ids)


def criar_guia(
    db: Session, usuario: Usuario, payload: schemas.GuiaCreate
) -> schemas.GuiaResponse:
    guia = ConsultaGuia(
        status="RASCUNHO",
        criado_por=usuario.id,
        atualizado_por=usuario.id,
    )
    dados = payload.model_dump()
    _aplicar_campos_guia(db, guia, dados, criacao=True)
    if guia.status == "APROVADO":
        guia.aprovado_por = usuario.id
        guia.aprovado_em = _agora()
    db.add(guia)
    try:
        db.flush()
        atualizar_trechos_guia(db, guia)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(guia)
    return obter_guia(db, usuario, guia.id_guia)


def _guia_para_gerenciar(db: Session, usuario: Usuario, id_guia: int) -> ConsultaGuia:
    if not usuario_gerencia(usuario):
        raise HTTPException(403, "Permissão insuficiente")
    return _carregar_guia(db, id_guia)


def atualizar_guia(
    db: Session, usuario: Usuario, id_guia: int, payload: schemas.GuiaUpdate
) -> schemas.GuiaResponse:
    guia = _guia_para_gerenciar(db, usuario, id_guia)
    dados = payload.model_dump(exclude_unset=True)
    _aplicar_campos_guia(db, guia, dados)
    guia.atualizado_por = usuario.id
    if guia.status == "APROVADO" and not guia.aprovado_por:
        guia.aprovado_por = usuario.id
        guia.aprovado_em = _agora()
    try:
        db.flush()
        atualizar_trechos_guia(db, guia)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(guia)
    return obter_guia(db, usuario, guia.id_guia)


def excluir_guia(db: Session, usuario: Usuario, id_guia: int) -> None:
    if not usuario_pode_excluir(usuario):
        raise HTTPException(403, "Permissão insuficiente")
    guia = _carregar_guia(db, id_guia)
    _remover_trechos(db, "GUIA", guia.id_guia)
    db.delete(guia)
    db.commit()


def aprovar_guia(db: Session, usuario: Usuario, id_guia: int) -> schemas.GuiaResponse:
    guia = _guia_para_gerenciar(db, usuario, id_guia)
    guia.status = "APROVADO"
    guia.aprovado_por = usuario.id
    guia.aprovado_em = _agora()
    guia.atualizado_por = usuario.id
    try:
        db.flush()
        atualizar_trechos_guia(db, guia)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(guia)
    return obter_guia(db, usuario, guia.id_guia)


def alterar_status_guia(
    db: Session, usuario: Usuario, id_guia: int, status: str
) -> schemas.GuiaResponse:
    guia = _guia_para_gerenciar(db, usuario, id_guia)
    guia.status = _validar_catalogo(status, catalogo.validar_status_guia)
    if guia.status == "APROVADO":
        guia.aprovado_por = usuario.id
        guia.aprovado_em = _agora()
    guia.atualizado_por = usuario.id
    try:
        db.flush()
        atualizar_trechos_guia(db, guia)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(guia)
    return obter_guia(db, usuario, guia.id_guia)


# ---------------------------------------------------------------------------
# Instalações
# ---------------------------------------------------------------------------

def _contar_vinculos_instalacoes(db: Session):
    docs = dict(
        db.query(
            consulta_documento_instalacao.c.id_subestacao,
            func.count(func.distinct(consulta_documento_instalacao.c.id_documento)),
        )
        .join(
            ConsultaDocumento,
            ConsultaDocumento.id_documento
            == consulta_documento_instalacao.c.id_documento,
        )
        .filter(ConsultaDocumento.status == "PUBLICADO")
        .group_by(consulta_documento_instalacao.c.id_subestacao)
        .all()
    )
    guias = dict(
        db.query(
            consulta_guia_instalacao.c.id_subestacao,
            func.count(func.distinct(consulta_guia_instalacao.c.id_guia)),
        )
        .join(
            ConsultaGuia,
            ConsultaGuia.id_guia == consulta_guia_instalacao.c.id_guia,
        )
        .filter(ConsultaGuia.status == "APROVADO")
        .group_by(consulta_guia_instalacao.c.id_subestacao)
        .all()
    )
    ativos = dict(
        db.query(Ativo.id_subestacao, func.count(Ativo.id_ativo))
        .group_by(Ativo.id_subestacao)
        .all()
    )
    return docs, guias, ativos


def _serializar_instalacao_resumo(
    instalacao: Subestacao,
    docs: dict[int, int],
    guias: dict[int, int],
    ativos: dict[int, int],
) -> schemas.InstalacaoResumo:
    return schemas.InstalacaoResumo(
        id_subestacao=instalacao.id_subestacao,
        nome=instalacao.nome,
        tipo_instalacao=getattr(instalacao, "tipo_instalacao", None),
        tensao_kv=float(instalacao.tensao_kv) if instalacao.tensao_kv is not None else None,
        localizacao=instalacao.localizacao,
        concessionaria=instalacao.concessionaria,
        total_documentos=docs.get(instalacao.id_subestacao, 0),
        total_guias=guias.get(instalacao.id_subestacao, 0),
        total_ativos=ativos.get(instalacao.id_subestacao, 0),
    )


def listar_instalacoes(db: Session) -> list[schemas.InstalacaoResumo]:
    instalacoes = (
        db.query(Subestacao)
        .filter(Subestacao.status == "ATIVA")
        .order_by(Subestacao.nome.asc())
        .all()
    )
    docs, guias, ativos = _contar_vinculos_instalacoes(db)
    return [
        _serializar_instalacao_resumo(instalacao, docs, guias, ativos)
        for instalacao in instalacoes
    ]


def detalhar_instalacao(
    db: Session, usuario: Optional[Usuario], id_subestacao: int
) -> schemas.InstalacaoDetalhe:
    instalacao = (
        db.query(Subestacao)
        .filter(Subestacao.id_subestacao == id_subestacao)
        .first()
    )
    if not instalacao:
        raise HTTPException(404, "Instalação não encontrada.")
    docs, guias, ativos = _contar_vinculos_instalacoes(db)
    resumo = _serializar_instalacao_resumo(instalacao, docs, guias, ativos)
    documentos = _serializar_documentos(
        db,
        _query_documentos(
            db,
            usuario,
            id_subestacao=id_subestacao,
            apenas_publicados=True,
        ).all(),
    )
    guias_lista = _serializar_guias(
        db,
        _query_guias(
            db,
            usuario,
            id_subestacao=id_subestacao,
            apenas_aprovados=True,
        ).all(),
    )
    return schemas.InstalacaoDetalhe(
        **resumo.model_dump(),
        documentos=documentos,
        guias=guias_lista,
    )
