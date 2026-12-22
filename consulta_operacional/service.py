"""Regras de negócio da Central de Consulta Operacional."""

import json
import os
import re
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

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

def obter_opcoes() -> schemas.OpcoesResponse:
    return schemas.OpcoesResponse(
        categorias=[schemas.CategoriaOption(**item) for item in catalogo.CATEGORIAS_DOCUMENTO],
        temas=[schemas.TemaOption(**item) for item in catalogo.TEMAS_OPERACIONAIS],
        situacoes=[schemas.CategoriaOption(**item) for item in catalogo.SITUACOES_DOCUMENTO],
        status_documento=[
            schemas.CategoriaOption(**item) for item in catalogo.STATUS_DOCUMENTO
        ],
        status_guia=[schemas.CategoriaOption(**item) for item in catalogo.STATUS_GUIA],
        rag=schemas.RagInfo(),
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


def _remover_trechos(db: Session, origem_tipo: str, origem_id: int):
    db.query(ConsultaRagTrecho).filter(
        ConsultaRagTrecho.origem_tipo == origem_tipo,
        ConsultaRagTrecho.origem_id == origem_id,
    ).delete(synchronize_session=False)


def atualizar_trechos_documento(db: Session, doc: ConsultaDocumento):
    _remover_trechos(db, "DOCUMENTO", doc.id_documento)
    if not bool(doc.permite_rag):
        return
    texto = (doc.conteudo_rag or "").strip() or (doc.descricao or "").strip()
    if not texto:
        return
    referencia = f"{doc.codigo} — {doc.titulo}"
    for ordem, trecho in enumerate(gerar_trechos(texto)):
        db.add(
            ConsultaRagTrecho(
                origem_tipo="DOCUMENTO",
                origem_id=doc.id_documento,
                ordem=ordem,
                referencia=referencia,
                titulo=doc.titulo,
                conteudo=trecho,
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
            )
        )


def buscar_trechos_rag(
    db: Session,
    usuario: Optional[Usuario],
    q: str,
    limite: int = 10,
) -> schemas.RagBuscaResponse:
    termos = _termos_busca(q)
    if not termos:
        return schemas.RagBuscaResponse(consulta=q or "", total=0, trechos=[])
    ids_documentos = [
        row[0]
        for row in db.query(ConsultaDocumento.id_documento)
        .filter(ConsultaDocumento.status == "PUBLICADO")
        .all()
    ]
    ids_guias = [
        row[0]
        for row in db.query(ConsultaGuia.id_guia)
        .filter(ConsultaGuia.status == "APROVADO")
        .all()
    ]
    condicoes_origem = []
    if ids_documentos:
        condicoes_origem.append(
            and_(
                ConsultaRagTrecho.origem_tipo == "DOCUMENTO",
                ConsultaRagTrecho.origem_id.in_(ids_documentos),
            )
        )
    if ids_guias:
        condicoes_origem.append(
            and_(
                ConsultaRagTrecho.origem_tipo == "GUIA",
                ConsultaRagTrecho.origem_id.in_(ids_guias),
            )
        )
    if not condicoes_origem:
        return schemas.RagBuscaResponse(consulta=q or "", total=0, trechos=[])

    query = db.query(ConsultaRagTrecho).filter(or_(*condicoes_origem))
    for termo in termos:
        query = query.filter(_like(ConsultaRagTrecho.conteudo, termo))
    candidatos = query.limit(500).all()

    def pontuar(trecho: ConsultaRagTrecho) -> float:
        texto = normalizar_texto(trecho.conteudo)
        return float(sum(texto.count(termo) for termo in termos))

    candidatos.sort(key=lambda item: (pontuar(item), -(item.ordem or 0)), reverse=True)
    limite_seguro = max(1, min(int(limite or 10), 50))
    trechos = [
        schemas.RagTrechoResponse(
            origem_tipo=item.origem_tipo,
            origem_id=item.origem_id,
            referencia=item.referencia,
            titulo=item.titulo,
            pagina_inicio=item.pagina_inicio,
            pagina_fim=item.pagina_fim,
            conteudo=item.conteudo,
            score=pontuar(item),
        )
        for item in candidatos[:limite_seguro]
    ]
    return schemas.RagBuscaResponse(
        consulta=q or "", total=len(candidatos), trechos=trechos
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
