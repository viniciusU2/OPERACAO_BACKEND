"""Rotas HTTP da Central de Consulta Operacional.

Prefixo: /consulta-operacional

Permissões (reaproveitando auth.dependencies.require_roles):
- leitura: admin, mantenedor, operador
- gestão (cadastro/edição/aprovação/status): admin, mantenedor
- exclusão: admin
"""

from __future__ import annotations

from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from auth.dependencies import require_roles
from consulta_operacional import catalogo, schemas, service
from consulta_operacional.models import ConsultaDocumento
from database import get_db
from models.auth_models import Usuario

router = APIRouter(
    prefix="/consulta-operacional", tags=["Consulta Operacional"]
)

LeituraUsuario = Depends(require_roles(*catalogo.ROLES_LEITURA))
GestaoUsuario = Depends(require_roles(*catalogo.ROLES_GESTAO))
ExclusaoUsuario = Depends(require_roles(*catalogo.ROLES_EXCLUSAO))


# ---------------------------------------------------------------------------
# Opções / busca global
# ---------------------------------------------------------------------------


@router.get("/opcoes", response_model=schemas.OpcoesResponse)
def obter_opcoes(
    _usuario: Usuario = LeituraUsuario,
    db: Session = Depends(get_db),
):
    return service.obter_opcoes(db)


@router.get("/busca", response_model=schemas.BuscaResponse)
def buscar(
    q: Optional[str] = Query(None, description="Termo de busca global"),
    categoria: Optional[str] = Query(None),
    tema: Optional[str] = Query(None),
    id_subestacao: Optional[int] = Query(None),
    usuario: Usuario = LeituraUsuario,
    db: Session = Depends(get_db),
):
    return service.buscar(
        db,
        usuario,
        q=q,
        categoria=categoria,
        tema=tema,
        id_subestacao=id_subestacao,
    )


# ---------------------------------------------------------------------------
# Documentos
# ---------------------------------------------------------------------------


@router.get("/documentos", response_model=list[schemas.DocumentoResponse])
def listar_documentos(
    busca: Optional[str] = Query(None),
    categoria: Optional[str] = Query(None),
    tema: Optional[str] = Query(None),
    id_subestacao: Optional[int] = Query(None),
    situacao: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    apenas_publicados: bool = Query(False),
    usuario: Usuario = LeituraUsuario,
    db: Session = Depends(get_db),
):
    return service.listar_documentos(
        db,
        usuario,
        busca=busca,
        categoria=categoria,
        tema=tema,
        id_subestacao=id_subestacao,
        situacao=situacao,
        status=status,
        apenas_publicados=apenas_publicados,
    )


@router.post(
    "/documentos",
    response_model=schemas.DocumentoResponse,
    status_code=status.HTTP_201_CREATED,
)
async def criar_documento(
    codigo: Optional[str] = Form(None),
    titulo: Optional[str] = Form(None),
    categoria: Optional[str] = Form(None),
    orgao_emissor: Optional[str] = Form(None),
    revisao: Optional[str] = Form(None),
    data_publicacao: Optional[str] = Form(None),
    vigencia_inicio: Optional[str] = Form(None),
    vigencia_fim: Optional[str] = Form(None),
    situacao: Optional[str] = Form(None),
    status_documento: Optional[str] = Form(None, alias="status"),
    tema: Optional[str] = Form(None),
    descricao: Optional[str] = Form(None),
    palavras_chave: Optional[str] = Form(None),
    url_externa: Optional[str] = Form(None),
    conteudo_rag: Optional[str] = Form(None),
    permite_rag: Optional[bool] = Form(None),
    instalacoes_ids: Optional[str] = Form(None),
    arquivo: Optional[UploadFile] = File(None),
    usuario: Usuario = GestaoUsuario,
    db: Session = Depends(get_db),
):
    dados = {
        "codigo": codigo,
        "titulo": titulo,
        "categoria": categoria,
        "orgao_emissor": orgao_emissor,
        "revisao": revisao,
        "data_publicacao": data_publicacao,
        "vigencia_inicio": vigencia_inicio,
        "vigencia_fim": vigencia_fim,
        "situacao": situacao,
        "status": status_documento,
        "tema": tema,
        "descricao": descricao,
        "palavras_chave": palavras_chave,
        "url_externa": url_externa,
        "conteudo_rag": conteudo_rag,
        "permite_rag": True if permite_rag is None else permite_rag,
        "instalacoes_ids": instalacoes_ids,
    }
    arquivo_tupla = None
    if arquivo is not None and (arquivo.filename or "").strip():
        conteudo = await arquivo.read()
        arquivo_tupla = (
            conteudo,
            arquivo.filename,
            arquivo.content_type or "application/pdf",
        )
    return service.criar_documento(
        db, usuario, dados, arquivo=arquivo_tupla
    )


@router.get(
    "/documentos/{id_documento}", response_model=schemas.DocumentoResponse
)
def obter_documento(
    id_documento: int,
    usuario: Usuario = LeituraUsuario,
    db: Session = Depends(get_db),
):
    return service.obter_documento(db, usuario, id_documento)


@router.put(
    "/documentos/{id_documento}", response_model=schemas.DocumentoResponse
)
async def atualizar_documento(
    id_documento: int,
    codigo: Optional[str] = Form(None),
    titulo: Optional[str] = Form(None),
    categoria: Optional[str] = Form(None),
    orgao_emissor: Optional[str] = Form(None),
    revisao: Optional[str] = Form(None),
    data_publicacao: Optional[str] = Form(None),
    vigencia_inicio: Optional[str] = Form(None),
    vigencia_fim: Optional[str] = Form(None),
    situacao: Optional[str] = Form(None),
    status_documento: Optional[str] = Form(None, alias="status"),
    tema: Optional[str] = Form(None),
    descricao: Optional[str] = Form(None),
    palavras_chave: Optional[str] = Form(None),
    url_externa: Optional[str] = Form(None),
    conteudo_rag: Optional[str] = Form(None),
    permite_rag: Optional[bool] = Form(None),
    instalacoes_ids: Optional[str] = Form(None),
    remover_arquivo: bool = Form(False),
    arquivo: Optional[UploadFile] = File(None),
    usuario: Usuario = GestaoUsuario,
    db: Session = Depends(get_db),
):
    campos = {
        "codigo": codigo,
        "titulo": titulo,
        "categoria": categoria,
        "orgao_emissor": orgao_emissor,
        "revisao": revisao,
        "data_publicacao": data_publicacao,
        "vigencia_inicio": vigencia_inicio,
        "vigencia_fim": vigencia_fim,
        "situacao": situacao,
        "status": status_documento,
        "tema": tema,
        "descricao": descricao,
        "palavras_chave": palavras_chave,
        "url_externa": url_externa,
        "conteudo_rag": conteudo_rag,
        "permite_rag": permite_rag,
        "instalacoes_ids": instalacoes_ids,
    }
    # Só envia os campos efetivamente informados no multipart.
    dados = {chave: valor for chave, valor in campos.items() if valor is not None}
    arquivo_tupla = None
    if arquivo is not None and (arquivo.filename or "").strip():
        conteudo = await arquivo.read()
        arquivo_tupla = (
            conteudo,
            arquivo.filename,
            arquivo.content_type or "application/pdf",
        )
    return service.atualizar_documento(
        db,
        usuario,
        id_documento,
        dados,
        arquivo=arquivo_tupla,
        remover_arquivo=remover_arquivo,
    )


@router.delete(
    "/documentos/{id_documento}", response_model=schemas.MensagemResponse
)
def excluir_documento(
    id_documento: int,
    usuario: Usuario = ExclusaoUsuario,
    db: Session = Depends(get_db),
):
    service.excluir_documento(db, usuario, id_documento)
    return schemas.MensagemResponse(message="Documento excluído com sucesso.")


@router.post(
    "/documentos/{id_documento}/aprovar",
    response_model=schemas.DocumentoResponse,
)
def aprovar_documento(
    id_documento: int,
    usuario: Usuario = GestaoUsuario,
    db: Session = Depends(get_db),
):
    return service.aprovar_documento(db, usuario, id_documento)


@router.patch(
    "/documentos/{id_documento}/status",
    response_model=schemas.DocumentoResponse,
)
def alterar_status_documento(
    id_documento: int,
    payload: schemas.StatusUpdate,
    usuario: Usuario = GestaoUsuario,
    db: Session = Depends(get_db),
):
    return service.alterar_status_documento(
        db, usuario, id_documento, payload.status, payload.situacao
    )


@router.get(
    "/documentos/{id_documento}/revisoes",
    response_model=list[schemas.DocumentoRevisaoResponse],
)
def listar_revisoes(
    id_documento: int,
    usuario: Usuario = GestaoUsuario,
    db: Session = Depends(get_db),
):
    return service.listar_revisoes(db, usuario, id_documento)


@router.get("/documentos/{id_documento}/arquivo")
def baixar_arquivo_documento(
    id_documento: int,
    usuario: Usuario = LeituraUsuario,
    db: Session = Depends(get_db),
):
    # Garante que usuários sem permissão de gestão só acessem publicados.
    service.obter_documento(db, usuario, id_documento)
    doc = db.get(ConsultaDocumento, id_documento)
    if not doc:
        raise HTTPException(404, "Documento não encontrado.")
    caminho = service.caminho_arquivo_documento(doc)
    if not caminho:
        raise HTTPException(404, "Arquivo do documento não encontrado.")
    nome = doc.arquivo_nome_original or f"{doc.codigo}.pdf"
    return FileResponse(
        caminho,
        media_type=doc.arquivo_mime or "application/pdf",
        filename=nome,
        content_disposition_type="inline",
    )


# ---------------------------------------------------------------------------
# Guias de consulta operacional
# ---------------------------------------------------------------------------


@router.get("/guias", response_model=list[schemas.GuiaResponse])
def listar_guias(
    busca: Optional[str] = Query(None),
    tema: Optional[str] = Query(None),
    id_subestacao: Optional[int] = Query(None),
    status_guia: Optional[str] = Query(None, alias="status"),
    apenas_aprovados: bool = Query(False),
    usuario: Usuario = LeituraUsuario,
    db: Session = Depends(get_db),
):
    return service.listar_guias(
        db,
        usuario,
        busca=busca,
        tema=tema,
        id_subestacao=id_subestacao,
        status=status_guia,
        apenas_aprovados=apenas_aprovados,
    )


@router.post(
    "/guias",
    response_model=schemas.GuiaResponse,
    status_code=status.HTTP_201_CREATED,
)
def criar_guia(
    payload: schemas.GuiaCreate,
    usuario: Usuario = GestaoUsuario,
    db: Session = Depends(get_db),
):
    return service.criar_guia(db, usuario, payload)


@router.get("/guias/{id_guia}", response_model=schemas.GuiaResponse)
def obter_guia(
    id_guia: int,
    usuario: Usuario = LeituraUsuario,
    db: Session = Depends(get_db),
):
    return service.obter_guia(db, usuario, id_guia)


@router.put("/guias/{id_guia}", response_model=schemas.GuiaResponse)
def atualizar_guia(
    id_guia: int,
    payload: schemas.GuiaUpdate,
    usuario: Usuario = GestaoUsuario,
    db: Session = Depends(get_db),
):
    return service.atualizar_guia(db, usuario, id_guia, payload)


@router.delete("/guias/{id_guia}", response_model=schemas.MensagemResponse)
def excluir_guia(
    id_guia: int,
    usuario: Usuario = ExclusaoUsuario,
    db: Session = Depends(get_db),
):
    service.excluir_guia(db, usuario, id_guia)
    return schemas.MensagemResponse(message="Guia excluído com sucesso.")


@router.post("/guias/{id_guia}/aprovar", response_model=schemas.GuiaResponse)
def aprovar_guia(
    id_guia: int,
    usuario: Usuario = GestaoUsuario,
    db: Session = Depends(get_db),
):
    return service.aprovar_guia(db, usuario, id_guia)


@router.patch("/guias/{id_guia}/status", response_model=schemas.GuiaResponse)
def alterar_status_guia(
    id_guia: int,
    payload: schemas.StatusUpdate,
    usuario: Usuario = GestaoUsuario,
    db: Session = Depends(get_db),
):
    return service.alterar_status_guia(db, usuario, id_guia, payload.status)


# ---------------------------------------------------------------------------
# Instalações
# ---------------------------------------------------------------------------


@router.get("/instalacoes", response_model=list[schemas.InstalacaoResumo])
def listar_instalacoes(
    _usuario: Usuario = LeituraUsuario,
    db: Session = Depends(get_db),
):
    return service.listar_instalacoes(db)


@router.get(
    "/instalacoes/{id_subestacao}", response_model=schemas.InstalacaoDetalhe
)
def detalhar_instalacao(
    id_subestacao: int,
    usuario: Usuario = LeituraUsuario,
    db: Session = Depends(get_db),
):
    return service.detalhar_instalacao(db, usuario, id_subestacao)


# ---------------------------------------------------------------------------
# Pesquisa inteligente (RAG híbrido com referências verificáveis)
# ---------------------------------------------------------------------------


@router.get("/rag/pesquisa", response_model=schemas.RagBuscaResponse)
@router.get("/rag/trechos", response_model=schemas.RagBuscaResponse)
def pesquisar_trechos_rag(
    q: str = Query(..., min_length=1, description="Consulta em linguagem natural"),
    limite: int = Query(10, ge=1, le=50),
    categoria: Optional[str] = Query(None, description="Filtro por categoria documental"),
    tema: Optional[str] = Query(None, description="Filtro por tema operacional"),
    id_subestacao: Optional[int] = Query(None, description="Filtro por instalação"),
    usuario: Usuario = LeituraUsuario,
    db: Session = Depends(get_db),
):
    return service.buscar_trechos_rag(
        db,
        usuario,
        q,
        limite=limite,
        categoria=categoria,
        tema=tema,
        id_subestacao=id_subestacao,
    )
