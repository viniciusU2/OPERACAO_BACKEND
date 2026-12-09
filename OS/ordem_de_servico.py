from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query
from pymysql import IntegrityError
from sqlalchemy import Integer, String, case, cast, func, or_, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload
from database import get_db
from utils.busca_inteligente import condicoes_textuais, termos_busca_inteligente
from utils.agenda_planos import horario_inicio_plano
from models.OS_models import OrdemServico
from OS.schemas import (
    BaixaOSLoteResponse,
    BaixaOSLoteTipoAtivo,
    GerarOsPlanosRequest,
    OrdemServicoCopiarLote,
    OrdemServicoCopiarLoteItem,
    OrdemServicoCopiarLoteResponse,
    OrdemServicoCreate,
    OrdemServicoCreateLote,
    OrdemServicoEdicaoLote,
    OrdemServicoEdicaoLoteResponse,
    OrdemServicoPaginadaResponse,
    OrdemServicoResponse,
    OrdemServicoUpdate,
)
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from database import get_db
from models.Ativo import Ativo, GrupoAtivo
from ATIVO.grupos_ativos import garantir_estrutura_grupo_ativo, sincronizar_grupos_ativos, validar_selecao_ativo
from models.instalacao_models import Subestacao
from models.fo import FuncaoOperacao
from models.SS_models import SolicitacaoServico
from models import OS_models
from models.livro_registro import LivroRegistro
from openpyxl import load_workbook
from openpyxl.drawing.image import Image
import shutil
import zipfile
from datetime import datetime
import os
import re
from fastapi.background import BackgroundTasks
from typing import List
from fastapi.responses import FileResponse
from auth.dependencies import get_current_user, require_roles
from utils.documentos_operacao import (
    especie_documento_por_ativo,
    normalizar_prioridade_operacao,
)
from OS.apr_service import (
    criar_frente_para_ordens,
    gerar_apr_xlsm,
    nome_arquivo_seguro as nome_arquivo_apr_seguro,
    obter_frente_por_os,
)
from models.APR_models import APR



router = APIRouter(prefix="/os", tags=["Ordem de Serviço"])


_ESTRUTURA_OS_GARANTIDA = False


def criterios_ordenacao_os():
    """Ordena pelo número central da OS, do maior para o menor."""
    numero_os = cast(
        func.substring_index(
            func.substring_index(OS_models.OrdemServico.numero_os, "-", 3),
            "-",
            -1,
        ),
        Integer,
    )
    return numero_os.desc(), OS_models.OrdemServico.numero_os.desc(), OS_models.OrdemServico.id_os.desc()


def garantir_colunas_os(db: Session):
    global _ESTRUTURA_OS_GARANTIDA
    if _ESTRUTURA_OS_GARANTIDA:
        return

    colunas = {
        "editado_por": "TEXT NULL",
        "id_frente_servico": "INT NULL",
    }

    for coluna, definicao in colunas.items():
        existe = db.execute(
            text("SHOW COLUMNS FROM ordem_servico LIKE :coluna"),
            {"coluna": coluna},
        ).first()
        if not existe:
            db.execute(text(f"ALTER TABLE ordem_servico ADD COLUMN {coluna} {definicao}"))

    indices = {
        "idx_os_subestacao_id_os": "(id_subestacao, id_os)",
        "idx_os_status_id_os": "(status, id_os)",
    }
    indices_existentes = {
        linha["Key_name"]
        for linha in db.execute(text("SHOW INDEX FROM ordem_servico")).mappings()
    }
    for nome, colunas_indice in indices.items():
        if nome not in indices_existentes:
            db.execute(text(f"CREATE INDEX {nome} ON ordem_servico {colunas_indice}"))

    db.commit()
    _ESTRUTURA_OS_GARANTIDA = True

def remover_arquivo(path: str):
    if os.path.exists(path):
        os.remove(path)


def nome_arquivo_seguro(texto: str):
    if not texto:
        return "sem_nome"
    
    # substitui tudo que não for letra/número por _
    return re.sub(r'[^A-Za-z0-9_-]', '_', texto)


ORDEM_FASE_ATIVO = {"AZ": 1, "BR": 2, "VM": 3}


def normalizar_fase_ordenacao(fase: str | None) -> str:
    return str(fase).strip().upper() if fase else ""


def ordenar_codigo_ativo(codigo: str | None) -> tuple:
    if not codigo:
        return (999, "")

    codigo_normalizado = str(codigo).strip().upper()
    match = re.match(r"(\d+)(.*)", codigo_normalizado)
    if match:
        return (int(match.group(1)), match.group(2))

    return (999, codigo_normalizado)


def chave_ordenacao_ativo(ativo: Ativo) -> tuple:
    fase = normalizar_fase_ordenacao(ativo.fase)
    return (
        ordenar_codigo_ativo(ativo.codigo_ativo),
        ORDEM_FASE_ATIVO.get(fase, 99),
        fase,
        ativo.id_ativo,
    )


MAPEAMENTO_CELULAS = {
    "NUM_OS": "H1",
    "NUM_SI": "H2",
    "ESPECIE": "A4",
    "CODIGO_ATIVO": "D4",
    "NUM_APR": "G4",
    "INSTALACAO": "A6",
    "LOCALIZACAO": "D6",
    "COMPLEMENTO": "G6",
    "ORIGENS": "A8",
    "DEFEITO": "F8",
    "ESQUEMA_SERVICOS": "A10",
    "PRIORIDADES": "F10",
    "RESPONSAVEL": "A12",
    "RESPONSAVEL_MANUTENCAO": "D26",
    "RESPONSAVEL_OPERACAO": "D32",
    "SUBSTITUTO": "F12",
    "DT_INICIO_PROGRAMADO": "A14",
    "DT_FIM_PROGRAMADO": "F14",
    "DESC_SERVICOS": "A16",
    "OBSERVACOES": "A18",
    "CAUSAS": "A20",
    "CAUSAS_SEC": "F20",
    "DT_ABERTURA_SS": "A22",
    "DT_INICIO_EXEC": "D22",
    "DT_FIM_EXEC": "G22",
    "DT_INICIO_EXEC2": "D27",
    "DT_FIM_EXEC2": "D33",
    "CENTRO_CUSTOS": "A24",
   
}


def limpar(valor):
    if valor is None:

        return ""
    if isinstance(valor, datetime):
        return valor.strftime("%d/%m/%Y %H:%M")
    return str(valor)

def gerar_xlsm(modelo, destino, contexto, mapeamento):
    shutil.copy(modelo, destino)
    img = Image("modelos/logo.jpg")  # caminho da sua logo
    # 🔽 Redimensiona a imagem
    img.width = 150
    img.height = 45

    wb = load_workbook(destino, keep_vba=True)
    ws = wb.active
    ws.add_image(img, "A1")
    
    if contexto.get("STATUS", "") == "ENCERRADA":
     ws["H26"] = "INICIADA"
     ws["H32"] = "ENCERRADA"

    for campo, celula in mapeamento.items():
        ws[celula] = contexto.get(campo, "")

    wb.save(destino)

def montar_contexto_os(os, ativo=None, grupo=None):

    codigo_ativo = None
    local = getattr(os, "localizacao", None)
    fase = getattr(os, "complemento", None)

    if ativo:
        codigo_ativo = ativo.codigo_ativo
        local =  ativo.bay
        fase = ativo.fase
    elif grupo:
        codigo_ativo = grupo.codigo_ativo
        local = grupo.bay
        fase = "AZ-BR-VM" if getattr(os, "escopo_ativo", None) == "GRUPO" else fase
    return {
        # ================= IDENTIFICAÇÃO =================
        "NUM_OS": limpar(os.numero_os),
        "NUM_SI": limpar(os.numero_si),
        "ESPECIE": limpar(os.especie),

        # 🔥 AQUI ESTÁ A MÁGICA
        "CODIGO_ATIVO": limpar(codigo_ativo),

        "NUM_APR": limpar(os.numero_apr),

        # ================= LOCALIZAÇÃO =================
        "INSTALACAO": limpar(os.instalacao),
        "LOCALIZACAO": limpar(local),
        "COMPLEMENTO": limpar(fase),

        # ================= DESCRIÇÃO =================
        "ORIGENS": limpar(os.origens),
        "DEFEITO": limpar(os.defeito),
        "ESQUEMA_SERVICOS": limpar(os.esquema_servicos),
        "DESC_SERVICOS": limpar(os.descricao_servicos),
        "OBSERVACOES": limpar(os.observacoes),

        # ================= CAUSAS =================
        "CAUSAS": limpar(os.causa_primaria),
        "CAUSAS_SEC": limpar(os.causa_secundaria),

        # ================= CONTROLE =================
        "PRIORIDADES": limpar(os.prioridade),
        "RESPONSAVEL": limpar(os.responsavel),
        "SUBSTITUTO": limpar(os.substituto),
        "RESPONSAVEL_MANUTENCAO": limpar(os.responsavel_manutencao),
        "RESPONSAVEL_OPERACAO": limpar(os.responsavel_operacao),
        "CENTRO_CUSTOS": limpar(os.centro_custos),
      

        # ================= DATAS =================
        "DT_ABERTURA_SS": limpar(os.data_abertura_ss),
        "DT_INICIO_PROGRAMADO": limpar(os.data_inicio_programado),
        "DT_FIM_PROGRAMADO": limpar(os.data_fim_programado),
        "DT_INICIO_EXEC": limpar(os.data_inicio_execucao),
        "DT_FIM_EXEC": limpar(os.data_fim_execucao),
        "DT_INICIO_EXEC2": limpar(os.data_inicio_execucao),
        "DT_FIM_EXEC2": limpar(os.data_fim_execucao),
        "STATUS": limpar(os.status),  # ✅ AQUI
    }

def obter_sigla_subestacao(subestacao: Subestacao) -> str:
    """Obtém a sigla derivada do cadastro da instalação.

    A tabela `subestacao` não possui uma coluna de sigla; o model a calcula
    a partir do nome (e preserva as siglas conhecidas). Isso evita depender da
    posição do ID em uma lista fixa.
    """
    sigla = str(getattr(subestacao, "sigla", "") or "").strip().upper()
    if not sigla:
        raise HTTPException(400, "Não foi possível definir a sigla da subestação")

    # Linhas de transmissão com mais de um circuito precisam manter
    # sequências independentes, seguindo o padrão já usado pelas SS.
    circuito = re.search(
        r"\bC\s*[-_]?\s*(\d+)\b",
        str(getattr(subestacao, "nome", "") or ""),
        re.IGNORECASE,
    )
    if circuito:
        sigla = f"{sigla}-C{circuito.group(1)}"

    return sigla


# =========================
# 🔥 GERAR NUMERO OS
# =========================
def gerar_numero_os(db: Session, sigla: str) -> tuple[str, str]:
    ano_atual = datetime.now().year

    def proxima_sequencia(padroes: tuple) -> int:
        numeros = []
        for coluna, regex, like_pattern in padroes:
            registros = db.query(coluna).filter(coluna.like(like_pattern)).all()
            for (numero,) in registros:
                match = re.search(regex, numero or "")
                if match:
                    numeros.append(int(match.group(1)))

        return max(numeros) + 1 if numeros else 1

    proxima_os = proxima_sequencia((
        (
            OS_models.OrdemServico.numero_os,
            rf"OS-{sigla}-(\d+)-{ano_atual}",
            f"OS-{sigla}-%-{ano_atual}%",
        ),
    ))
    proxima_apr_disponivel = proxima_sequencia((
        (
            OS_models.OrdemServico.numero_apr,
            rf"APR-{sigla}-(\d+)-{ano_atual}",
            f"APR-{sigla}-%-{ano_atual}%",
        ),
        (
            APR.numero_apr,
            rf"APR-{sigla}-(\d+)-{ano_atual}",
            f"APR-{sigla}-%-{ano_atual}%",
        ),
    ))

    proxima_apr = max(proxima_os, proxima_apr_disponivel)

    return (
        f"OS-{sigla}-{str(proxima_os).zfill(4)}-{ano_atual}",
        f"APR-{sigla}-{str(proxima_apr).zfill(4)}-{ano_atual}",
    )


# =========================
# 🔥 CRIAR ORDEM DE SERVIÇO
# =========================
@router.post("", response_model=OrdemServicoCreate)
def criar_ordem_servico(
    os_data: OrdemServicoCreate,
    db: Session = Depends(get_db)
):
    print(os_data)

    # 🔹 Validação de datas
    if (
        os_data.data_inicio_programado
        and os_data.data_fim_programado
        and os_data.data_fim_programado < os_data.data_inicio_programado
    ):
        raise HTTPException(
            status_code=400,
            detail="Data final não pode ser anterior à data inicial"
        )

    # 🔹 Validar Subestação
    if not os_data.id_subestacao:
        raise HTTPException(400, "Subestação é obrigatória")

    sub = db.query(Subestacao).filter(
        Subestacao.id_subestacao == os_data.id_subestacao
    ).first()

    if not sub:
        raise HTTPException(400, "Subestação inválida")

    # 🔹 Define nome da instalação
    os_data.instalacao = sub.nome

    sigla = obter_sigla_subestacao(sub)

    # 🔹 Validar escopo da instalação / ativo
    sem_ativo = not os_data.id_ativo and not os_data.id_grupo_ativo
    if sem_ativo:
        if sub.tipo_instalacao != "LINHA_TRANSMISSAO":
            raise HTTPException(400, "Selecione um ativo para esta instalação")
        if not os_data.id_funcao_operacao:
            raise HTTPException(400, "Selecione a função de transmissão da linha")
        funcao = db.query(FuncaoOperacao).filter(
            FuncaoOperacao.id_funcao_operacao == os_data.id_funcao_operacao,
            FuncaoOperacao.id_subestacao == os_data.id_subestacao,
        ).first()
        if not funcao:
            raise HTTPException(400, "Função de transmissão inválida para esta linha")
        os_data.escopo_ativo = "FUNCAO"
        os_data.especie = "LINHA DE TRANSMISSÃO"
        grupo = None
    else:
        grupo = validar_selecao_ativo(
            db,
            os_data.id_subestacao,
            os_data.id_funcao_operacao,
            os_data.id_grupo_ativo,
            os_data.escopo_ativo,
            os_data.id_ativo,
        )
    ativo = None
    codigo_ativo = None

    if os_data.id_ativo:
        ativo = db.query(Ativo).filter(
            Ativo.id_ativo == os_data.id_ativo
        ).first()

        if not ativo:
            raise HTTPException(400, "Ativo inválido")

        codigo_ativo = ativo.codigo_ativo

    # 🔥 GERAR NUMERO OS
    if ativo:
        os_data.especie = especie_documento_por_ativo(ativo) or os_data.especie
    elif grupo:
        especie_do_grupo = next(
            (item.especie for item in grupo.ativos if getattr(item, "especie", None)),
            None,
        )
        os_data.especie = especie_do_grupo or (grupo.tipo_ativo.nome if grupo.tipo_ativo else None) or os_data.especie

    os_data.prioridade = normalizar_prioridade_operacao(os_data.prioridade)
    os_data.numero_os, os_data.numero_apr = gerar_numero_os(db, sigla)

    # 🔹 Criar OS
    data = os_data.dict(exclude={"codigo_ativo"})
    nova_os = OS_models.OrdemServico(**data)
    print(data)

    db.add(nova_os)

    try:
        db.flush()
        criar_frente_para_ordens(
            db,
            [nova_os],
            origem="MANUAL",
            numero_apr=nova_os.numero_apr,
            usuario=nova_os.emissor,
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail="Erro ao gerar numero da OS/APR. Tente novamente."
        )
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Erro ao criar Frente de Servico/APR da OS: {str(exc)}"
        )

    db.refresh(nova_os)

    # -------------------------
    # 🔥 GERAR XLSM
    # -------------------------
    pasta_saida = "saida"
    os.makedirs(pasta_saida, exist_ok=True)

    contexto = montar_contexto_os(os_data, ativo, grupo)

    numero_os_safe = nome_arquivo_seguro(nova_os.numero_os)
    nome_arquivo = f"{numero_os_safe}.xlsm"
    caminho_saida = os.path.join(pasta_saida, nome_arquivo)

    gerar_xlsm(
        modelo="modelos/MODELO_OS.xlsx",
        destino=caminho_saida,
        contexto=contexto,
        mapeamento=MAPEAMENTO_CELULAS
    )

    return nova_os



@router.get("/{id_os}/apr/download")
def baixar_apr_os(id_os: int, db: Session = Depends(get_db)):
    os_db = (
        db.query(OS_models.OrdemServico)
        .filter(OS_models.OrdemServico.id_os == id_os)
        .first()
    )

    if not os_db:
        raise HTTPException(status_code=404, detail="OS nao encontrada")

    frente = obter_frente_por_os(db, os_db, criar_se_nao_existir=True)
    if not frente:
        raise HTTPException(status_code=404, detail="APR nao encontrada para esta OS")

    apr = frente.apr or db.query(APR).filter(APR.id_frente_servico == frente.id_frente_servico).first()
    if not apr:
        raise HTTPException(status_code=404, detail="APR nao encontrada para esta Frente de Servico")

    pasta_temp = "temp"
    os.makedirs(pasta_temp, exist_ok=True)
    numero_apr_safe = nome_arquivo_apr_seguro(apr.numero_apr)
    caminho_apr = os.path.join(pasta_temp, f"{numero_apr_safe}.xlsm")

    gerar_apr_xlsm(db, frente, caminho_apr)
    db.commit()

    return FileResponse(
        path=caminho_apr,
        filename=f"{numero_apr_safe}.xlsm",
        media_type="application/vnd.ms-excel.sheet.macroEnabled.12",
    )


@router.get("/{id_os}/download-pacote")
def baixar_os_com_apr(id_os: int, db: Session = Depends(get_db)):
    os_db = (
        db.query(OS_models.OrdemServico)
        .filter(OS_models.OrdemServico.id_os == id_os)
        .first()
    )

    if not os_db:
        raise HTTPException(status_code=404, detail="OS n?o encontrada")

    ativo = None
    if os_db.id_ativo:
        ativo = db.query(Ativo).filter(Ativo.id_ativo == os_db.id_ativo).first()

    frente = obter_frente_por_os(db, os_db, criar_se_nao_existir=True)
    if not frente:
        raise HTTPException(status_code=404, detail="APR n?o encontrada para esta OS")

    apr = frente.apr or db.query(APR).filter(APR.id_frente_servico == frente.id_frente_servico).first()
    if not apr:
        raise HTTPException(status_code=404, detail="APR n?o encontrada para esta Frente de Servi?o")

    pasta_temp = "temp"
    os.makedirs(pasta_temp, exist_ok=True)

    numero_os_safe = nome_arquivo_seguro(os_db.numero_os)
    numero_apr_safe = nome_arquivo_apr_seguro(apr.numero_apr)
    caminho_os = os.path.join(pasta_temp, f"{numero_os_safe}.xlsm")
    caminho_apr = os.path.join(pasta_temp, f"{numero_apr_safe}.xlsm")
    caminho_zip = os.path.join(pasta_temp, f"PACOTE_{numero_os_safe}.zip")

    gerar_xlsm(
        modelo="modelos/MODELO_OS.xlsx",
        destino=caminho_os,
        contexto=montar_contexto_os(os_db, ativo, os_db.grupo_ativo),
        mapeamento=MAPEAMENTO_CELULAS,
    )
    gerar_apr_xlsm(db, frente, caminho_apr)
    db.commit()

    with zipfile.ZipFile(caminho_zip, "w", zipfile.ZIP_DEFLATED) as pacote:
        pacote.write(caminho_os, arcname=f"{numero_os_safe}.xlsm")
        pacote.write(caminho_apr, arcname=f"{numero_apr_safe}.xlsm")

    return FileResponse(
        path=caminho_zip,
        filename=f"PACOTE_{numero_os_safe}.zip",
        media_type="application/zip",
    )


@router.get("/{id_os}/download")
def baixar_os(id_os: int, db: Session = Depends(get_db)):

    # 🔹 Buscar OS
    os_db = (
        db.query(OS_models.OrdemServico)
        .filter(OS_models.OrdemServico.id_os == id_os)
        .first()
    )

    if not os_db:
        raise HTTPException(
            status_code=404,
            detail="OS não encontrada"
        )

    # 🔹 Buscar ativo (se existir)
    ativo = None
    if os_db.id_ativo:
        ativo = db.query(Ativo).filter(
            Ativo.id_ativo == os_db.id_ativo
        ).first()

    # 🔹 Montar contexto
    contexto = montar_contexto_os(os_db, ativo, os_db.grupo_ativo)

    # 🔹 Nome seguro
    numero_os_safe = nome_arquivo_seguro(os_db.numero_os)
    nome_arquivo = f"{numero_os_safe}.xlsm"

    # 🔹 Caminho temporário
    pasta_temp = "temp"
    os.makedirs(pasta_temp, exist_ok=True)

    caminho_saida = os.path.join(pasta_temp, nome_arquivo)

    # 🔹 Gerar arquivo na hora
    gerar_xlsm(
        modelo="modelos/MODELO_OS.xlsx",  # ⚠️ importante ser XLSM
        destino=caminho_saida,
        contexto=contexto,
        mapeamento=MAPEAMENTO_CELULAS
    )

    # 🔹 Retornar arquivo
    return FileResponse(
        path=caminho_saida,
        filename=nome_arquivo,
        media_type="application/octet-stream"
    )


@router.get("/subestacao/1/gerar-os")
def gerar_os_subestacao(db: Session = Depends(get_db)):

    # 🔹 Buscar todas as OS da subestação 1
    ordens = (
        db.query(OS_models.OrdemServico)
        .filter(OS_models.OrdemServico.id_subestacao == 1)
        .all()
    )

    if not ordens:
        raise HTTPException(
            status_code=404,
            detail="Nenhuma OS encontrada para essa subestação"
        )

    # 🔹 Criar pasta de saída
    pasta_saida = "saida"
    os.makedirs(pasta_saida, exist_ok=True)

    arquivos_gerados = []

    for os_db in ordens:

        # 🔹 Buscar ativo (se existir)
        ativo = None
        if os_db.id_ativo:
            ativo = db.query(Ativo).filter(
                Ativo.id_ativo == os_db.id_ativo
            ).first()

        # 🔹 Montar contexto
        contexto = montar_contexto_os(os_db, ativo, os_db.grupo_ativo)

        # 🔹 Nome seguro
        numero_os_safe = nome_arquivo_seguro(os_db.numero_os)
        nome_arquivo = f"{numero_os_safe}.xlsm"

        caminho_saida = os.path.join(pasta_saida, nome_arquivo)

        # 🔹 Gerar arquivo
        gerar_xlsm(
            modelo="modelos/MODELO_OS.xlsx",
            destino=caminho_saida,
            contexto=contexto,
            mapeamento=MAPEAMENTO_CELULAS
        )

        arquivos_gerados.append(nome_arquivo)

    return {
        "message": "Arquivos gerados com sucesso",
        "total": len(arquivos_gerados),
        "arquivos": arquivos_gerados
    }


@router.get("", response_model=List[OrdemServicoResponse])
def listar_os(
    id_ativo: int | None = None,
    db: Session = Depends(get_db)
):
    garantir_colunas_os(db)
    query = db.query(OS_models.OrdemServico).options(
        selectinload(OS_models.OrdemServico.ativo).selectinload(Ativo.tipo_ativo)
    )

    if id_ativo:
        query = query.filter(
            OS_models.OrdemServico.id_ativo == id_ativo
        )

    return query.order_by(*criterios_ordenacao_os()).all()


@router.get("/paginado", response_model=OrdemServicoPaginadaResponse)
def listar_os_paginado(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    search: str | None = None,
    status: str | None = None,
    id_subestacao: int | None = None,
    esquema_servicos: str | None = None,
    id_tipo_ativo: int | None = None,
    filter_field: list[str] = Query(default=[]),
    filter_value: list[str] = Query(default=[]),
    db: Session = Depends(get_db),
):
    garantir_colunas_os(db)
    query = db.query(OS_models.OrdemServico)

    if search and search.strip():
        query = query.outerjoin(
            Ativo, OS_models.OrdemServico.id_ativo == Ativo.id_ativo
        ).outerjoin(
            GrupoAtivo, OS_models.OrdemServico.id_grupo_ativo == GrupoAtivo.id_grupo_ativo
        )
        for palavra in termos_busca_inteligente(search):
            termo = f"%{palavra}%"
            query = query.filter(or_(
                *condicoes_textuais(OS_models.OrdemServico, palavra),
                Ativo.codigo_ativo.ilike(termo),
                Ativo.bay.ilike(termo),
                Ativo.fase.ilike(termo),
                GrupoAtivo.codigo_ativo.ilike(termo),
            ))
    if status and status != "all":
        query = query.filter(OS_models.OrdemServico.status == status)
    if id_subestacao:
        query = query.filter(OS_models.OrdemServico.id_subestacao == id_subestacao)
    if esquema_servicos and esquema_servicos != "all":
        query = query.filter(OS_models.OrdemServico.esquema_servicos.ilike(f"%{esquema_servicos.strip()}%"))
    if id_tipo_ativo:
        query = query.filter(or_(
            OS_models.OrdemServico.id_ativo.in_(
                db.query(Ativo.id_ativo).filter(Ativo.id_tipo_ativo == id_tipo_ativo)
            ),
            OS_models.OrdemServico.id_grupo_ativo.in_(
                db.query(GrupoAtivo.id_grupo_ativo).filter(GrupoAtivo.id_tipo_ativo == id_tipo_ativo)
            ),
        ))
    colunas = {coluna.name for coluna in OS_models.OrdemServico.__table__.columns}
    for campo, valor in zip(filter_field, filter_value):
        if campo in colunas and valor.strip():
            query = query.filter(cast(getattr(OS_models.OrdemServico, campo), String).ilike(f"%{valor.strip()}%"))

    total = query.count()
    items = (
        query.options(
            selectinload(OS_models.OrdemServico.ativo).selectinload(Ativo.tipo_ativo),
            selectinload(OS_models.OrdemServico.grupo_ativo).selectinload(GrupoAtivo.tipo_ativo),
        )
        .order_by(*criterios_ordenacao_os())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
    }

@router.get("/ativo/{id_ativo}", response_model=List[OrdemServicoResponse])
def listar_os(
    id_ativo: int,
    db: Session = Depends(get_db)
):
    garantir_colunas_os(db)
    return (
        db.query(OS_models.OrdemServico)
        .options(
            selectinload(OS_models.OrdemServico.ativo).selectinload(Ativo.tipo_ativo)
        )
        .filter(OS_models.OrdemServico.id_ativo == id_ativo)
        .order_by(*criterios_ordenacao_os())
        .all()
    )


@router.put("/{id_os}")
def editar_ordem_servico(
    id_os: int,
    dados: dict,
    db: Session = Depends(get_db),
    usuario=Depends(get_current_user),
):
    garantir_colunas_os(db)
    campos_somente_leitura = {
        "id_tipo_ativo",
        "tipo_ativo",
        "codigo_ativo",
        "fase",
        "ativo",
        "subestacao",
        "id_subestacao",
        "id_ativo",
        "id_grupo_ativo",
        "id_funcao_operacao",
        "escopo_ativo",
        "criado_em",
        "emissor",
    }

    os_db = (
        db.query(OS_models.OrdemServico)
        .filter(OS_models.OrdemServico.id_os == id_os)
        .first()
    )

    if not os_db:
        raise HTTPException(
            status_code=404,
            detail="Ordem de Serviço não encontrada"
        )


    # Atualiza campos primeiro
    for campo, valor in dados.items():
        if campo in campos_somente_leitura:
            continue
        if hasattr(os_db, campo):
            setattr(os_db, campo, valor)

    # Atualiza instalação baseado na subestação
    if dados.get("id_subestacao"):
        sub = db.query(Subestacao).filter(
            Subestacao.id_subestacao == dados["id_subestacao"]  # ✅ CORRETO
        ).first()

        if not sub:
            raise HTTPException(400, "Subestação inválida")

        os_db.instalacao = sub.nome  # ✅ objeto SQLAlchemy

        


    if os_db.id_ativo:
        ativo = db.query(Ativo).filter(Ativo.id_ativo == os_db.id_ativo).first()
        if ativo:
            os_db.especie = especie_documento_por_ativo(ativo) or os_db.especie

    os_db.prioridade = normalizar_prioridade_operacao(os_db.prioridade)
    os_db.editado_por = getattr(usuario, "nome", None) or getattr(usuario, "email", None)

    status_atualizado = str(os_db.status or "").strip().upper()

    try:
        if os_db.numero_ss and status_atualizado in {"ENCERRADA", "CONCLUIDA"}:
            ss_vinculada = db.query(SolicitacaoServico).filter(
                SolicitacaoServico.numero_ss == os_db.numero_ss
            ).first()
            if ss_vinculada:
                ss_vinculada.status = "ENCERRADA"
                ss_vinculada.numero_os = os_db.numero_os

        db.commit()
        db.refresh(os_db)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Número da OS já existe"
        )

    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=str(getattr(exc, "orig", exc))
        )

    if status_atualizado in {"ENCERRADA", "CONCLUIDA"}:
        try:
            avancar_execucoes_plano_por_os(db, os_db)
            db.commit()
            db.refresh(os_db)
        except SQLAlchemyError:
            db.rollback()

    return os_db

def parse_ids_os(ids: str) -> list[int]:
    """Converte "1, 2,3" em [1, 2, 3], sem repetir."""
    try:
        lista = [int(parte) for parte in ids.split(",") if parte.strip()]
    except ValueError:
        raise HTTPException(status_code=400, detail="IDs de OS invalidos")

    if not lista:
        raise HTTPException(status_code=400, detail="Informe ao menos uma OS")

    return list(dict.fromkeys(lista))


@router.get("/lote", response_model=List[OrdemServicoResponse])
def listar_os_por_ids(
    ids: str = Query(..., description="IDs de OS separados por virgula"),
    db: Session = Depends(get_db),
):
    """Retorna as OS selecionadas (usado pela pagina de edicao em lote)."""
    garantir_colunas_os(db)

    lista_ids = parse_ids_os(ids)

    return (
        db.query(OS_models.OrdemServico)
        .options(
            selectinload(OS_models.OrdemServico.ativo).selectinload(Ativo.tipo_ativo)
        )
        .filter(OS_models.OrdemServico.id_os.in_(lista_ids))
        .order_by(OS_models.OrdemServico.id_os)
        .all()
    )


@router.get("/{id_os}", response_model=OrdemServicoResponse)
def buscar_os_por_id(
    id_os: int,
    db: Session = Depends(get_db)
):
    garantir_colunas_os(db)
    os = (
        db.query(OS_models.OrdemServico)
        .filter(OS_models.OrdemServico.id_os == id_os)
        .first()
    )

    if not os:
        raise HTTPException(
            status_code=404,
            detail="Os não encontrado"
        )

    return os

@router.delete("/{id_os}")
def deletar_os(
    id_os: int,
    db: Session = Depends(get_db),
    _usuario=Depends(require_roles("admin")),
):

    os = db.query(OrdemServico).filter(
        OrdemServico.id_os == id_os
    ).first()

    if not os:
        raise HTTPException(status_code=404, detail="OS não encontrada")

    try:
        db.execute(
            text("DELETE FROM frente_servico_os WHERE id_os = :id_os"),
            {"id_os": id_os},
        )
        db.execute(
            text("UPDATE plano_execucao SET id_os = NULL WHERE id_os = :id_os"),
            {"id_os": id_os},
        )
        db.execute(
            text("UPDATE inspecao SET id_os = NULL WHERE id_os = :id_os"),
            {"id_os": id_os},
        )
        db.execute(
            text("UPDATE livro_registro SET id_os = NULL WHERE id_os = :id_os"),
            {"id_os": id_os},
        )
        db.delete(os)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Erro ao excluir OS: {str(exc)}",
        )

    return {"message": "OS excluida com sucesso"}


def normalizar_texto_filtro(valor: str | None):
    return str(valor or "").strip().upper()


def chave_ordenacao_codigo(codigo: str | None):
    codigo_normalizado = normalizar_texto_filtro(codigo)
    match = re.search(r"(\d+)", codigo_normalizado)
    if match:
        return (int(match.group(1)), codigo_normalizado)
    return (999999, codigo_normalizado)


def indice_fase(fase: str | None):
    ordem = {
        "AZ": 0,
        "BR": 1,
        "VM": 2,
        "A": 0,
        "B": 1,
        "C": 2,
        "TRIFASICO": 0,
        "NA": 0,
        "N/A": 0,
    }
    return ordem.get(normalizar_texto_filtro(fase), 0)


def derivar_responsaveis_os(
    db: Session,
    id_tipo_ativo: int,
    id_subestacao: int | None,
):
    query = (
        db.query(OS_models.OrdemServico)
        .join(Ativo, Ativo.id_ativo == OS_models.OrdemServico.id_ativo)
        .filter(
            Ativo.id_tipo_ativo == id_tipo_ativo,
            (
                (OS_models.OrdemServico.responsavel_manutencao.isnot(None))
                | (OS_models.OrdemServico.responsavel_operacao.isnot(None))
                | (OS_models.OrdemServico.responsavel.isnot(None))
            ),
        )
    )

    if id_subestacao:
        query = query.filter(OS_models.OrdemServico.id_subestacao == id_subestacao)

    referencia = query.order_by(
        OS_models.OrdemServico.data_fim_execucao.desc(),
        OS_models.OrdemServico.criado_em.desc(),
        OS_models.OrdemServico.id_os.desc(),
    ).first()

    if not referencia:
        return None, None

    return (
        referencia.responsavel_manutencao or referencia.responsavel,
        referencia.responsavel_operacao,
    )


@router.post("/baixa-lote-tipo-ativo", response_model=BaixaOSLoteResponse)
def baixar_os_lote_por_tipo_ativo(
    payload: BaixaOSLoteTipoAtivo,
    db: Session = Depends(get_db),
    _usuario=Depends(require_roles("admin", "mantenedor", "operador")),
):
    if payload.incremento_minutos_por_fase < 0:
        raise HTTPException(
            status_code=400,
            detail="incremento_minutos_por_fase nao pode ser negativo",
        )

    if payload.data_fim_execucao and payload.data_fim_execucao < payload.data_inicio_execucao:
        raise HTTPException(
            status_code=400,
            detail="data_fim_execucao nao pode ser anterior a data_inicio_execucao",
        )

    query = (
        db.query(OS_models.OrdemServico)
        .join(Ativo, Ativo.id_ativo == OS_models.OrdemServico.id_ativo)
        .filter(Ativo.id_tipo_ativo == payload.id_tipo_ativo)
    )

    if payload.id_subestacao:
        query = query.filter(OS_models.OrdemServico.id_subestacao == payload.id_subestacao)

    status_origem = payload.status_origem or ["ABERTA", "PROGRAMADA", "EM_EXECUCAO"]
    if status_origem:
        query = query.filter(OS_models.OrdemServico.status.in_(status_origem))

    if payload.bays:
        bays_normalizados = {normalizar_texto_filtro(bay) for bay in payload.bays}
    else:
        bays_normalizados = set()

    ordens = query.all()

    if payload.bays:
        ordens = [
            ordem
            for ordem in ordens
            if normalizar_texto_filtro(ordem.ativo.bay if ordem.ativo else ordem.localizacao)
            in bays_normalizados
        ]

    if not ordens:
        raise HTTPException(
            status_code=404,
            detail="Nenhuma OS encontrada para baixa com os filtros informados",
        )

    ordens.sort(
        key=lambda ordem: (
            normalizar_texto_filtro(ordem.ativo.bay if ordem.ativo else ordem.localizacao),
            chave_ordenacao_codigo(ordem.ativo.codigo_ativo if ordem.ativo else ordem.codigo_ativo),
            indice_fase(ordem.ativo.fase if ordem.ativo else ordem.complemento),
            ordem.id_os,
        )
    )

    responsavel_manutencao = payload.responsavel_manutencao
    responsavel_operacao = payload.responsavel_operacao

    if payload.derivar_responsaveis and (
        not responsavel_manutencao or not responsavel_operacao
    ):
        manutencao_derivada, operacao_derivada = derivar_responsaveis_os(
            db,
            payload.id_tipo_ativo,
            payload.id_subestacao,
        )
        responsavel_manutencao = responsavel_manutencao or manutencao_derivada
        responsavel_operacao = responsavel_operacao or operacao_derivada

    duracao = None
    if payload.data_fim_execucao:
        duracao = payload.data_fim_execucao - payload.data_inicio_execucao

    por_bay: dict[str, int] = {}
    ordens_atualizadas = []
    indice_por_bay_fase: dict[str, dict[str, int]] = {}

    for ordem in ordens:
        ativo = ordem.ativo
        bay = normalizar_texto_filtro(ativo.bay if ativo else ordem.localizacao) or "SEM_BAY"
        fase = normalizar_texto_filtro(ativo.fase if ativo else ordem.complemento)

        fases_do_bay = indice_por_bay_fase.setdefault(bay, {})
        if fase not in fases_do_bay:
            fases_do_bay[fase] = len(fases_do_bay)

        offset = timedelta(
            minutes=payload.incremento_minutos_por_fase * fases_do_bay[fase]
        )
        inicio_execucao = payload.data_inicio_execucao + offset
        fim_execucao = inicio_execucao + duracao if duracao else inicio_execucao

        ordem.status = payload.status_destino
        ordem.data_inicio_execucao = inicio_execucao
        ordem.data_fim_execucao = fim_execucao

        if responsavel_manutencao:
            ordem.responsavel_manutencao = responsavel_manutencao
        if responsavel_operacao:
            ordem.responsavel_operacao = responsavel_operacao

        if payload.observacao_baixa:
            observacoes = ordem.observacoes or ""
            separador = "\n" if observacoes else ""
            ordem.observacoes = f"{observacoes}{separador}{payload.observacao_baixa}"

        if ordem.numero_ss and str(payload.status_destino or "").strip().upper() in {
            "ENCERRADA",
            "CONCLUIDA",
        }:
            ss_vinculada = db.query(SolicitacaoServico).filter(
                SolicitacaoServico.numero_ss == ordem.numero_ss
            ).first()
            if ss_vinculada:
                ss_vinculada.status = "ENCERRADA"
                ss_vinculada.numero_os = ordem.numero_os

        por_bay[bay] = por_bay.get(bay, 0) + 1
        ordens_atualizadas.append(ordem)

    try:
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=str(getattr(exc, "orig", exc))
        )

    if str(payload.status_destino or "").strip().upper() in {
        "ENCERRADA",
        "CONCLUIDA",
    }:
        try:
            for ordem in ordens_atualizadas:
                avancar_execucoes_plano_por_os(db, ordem, ordem.data_fim_execucao)
            db.commit()
        except SQLAlchemyError:
            db.rollback()

    for ordem in ordens_atualizadas:
        db.refresh(ordem)

    return {
        "mensagem": "Baixa em lote realizada com sucesso",
        "total": len(ordens_atualizadas),
        "por_bay": por_bay,
        "ordens": [
            {
                "id_os": ordem.id_os,
                "numero_os": ordem.numero_os,
                "codigo_ativo": ordem.codigo_ativo,
                "bay": ordem.ativo.bay if ordem.ativo else ordem.localizacao,
                "fase": ordem.ativo.fase if ordem.ativo else ordem.complemento,
                "status": ordem.status,
                "data_inicio_execucao": ordem.data_inicio_execucao,
                "data_fim_execucao": ordem.data_fim_execucao,
                "responsavel_manutencao": ordem.responsavel_manutencao,
                "responsavel_operacao": ordem.responsavel_operacao,
            }
            for ordem in ordens_atualizadas
        ],
    }


STATUS_OS_EDICAO_LOTE = {
    "ABERTA",
    "PROGRAMADA",
    "EM_EXECUCAO",
    "ENCERRADA",
    "CONCLUIDA",
    "CANCELADA",
}

CAMPOS_EDICAO_LOTE = (
    "status",
    "data_abertura_ss",
    "data_inicio_programado",
    "data_fim_programado",
    "data_inicio_execucao",
    "data_fim_execucao",
    "prioridade",
    "responsavel",
    "substituto",
    "centro_custos",
    "responsavel_manutencao",
    "responsavel_operacao",
)

CAMPOS_TEXTO_EDICAO_LOTE = {
    "prioridade",
    "responsavel",
    "substituto",
    "centro_custos",
    "responsavel_manutencao",
    "responsavel_operacao",
}


def campos_edicao_lote(payload: OrdemServicoEdicaoLote) -> dict:
    """Somente os campos enviados explicitamente no JSON."""
    return {
        campo: getattr(payload, campo)
        for campo in CAMPOS_EDICAO_LOTE
        if campo in payload.model_fields_set
    }


def normalizar_status_os(valor: str | None) -> str | None:
    if valor is None:
        return None
    return str(valor).strip().upper()


def validar_edicao_lote_os(ordem, alteracoes: dict) -> str | None:
    if "status" in alteracoes:
        status = normalizar_status_os(alteracoes["status"])
        if not status:
            return "status nao pode ficar vazio"
        if status not in STATUS_OS_EDICAO_LOTE:
            return f"status invalido: {alteracoes['status']!r}"

    inicio_programado = alteracoes.get(
        "data_inicio_programado", ordem.data_inicio_programado
    )
    fim_programado = alteracoes.get(
        "data_fim_programado", ordem.data_fim_programado
    )
    inicio_execucao = alteracoes.get(
        "data_inicio_execucao", ordem.data_inicio_execucao
    )
    fim_execucao = alteracoes.get("data_fim_execucao", ordem.data_fim_execucao)

    if inicio_programado and fim_programado and fim_programado < inicio_programado:
        return "fim programado anterior ao inicio programado"
    if inicio_execucao and fim_execucao and fim_execucao < inicio_execucao:
        return "fim da execucao anterior ao inicio da execucao"

    status_final = normalizar_status_os(alteracoes.get("status", ordem.status))

    if status_final == "PROGRAMADA" and not (inicio_programado and fim_programado):
        return "status PROGRAMADA exige inicio e fim programados"

    if status_final in {"ENCERRADA", "CONCLUIDA"}:
        if not inicio_execucao:
            return f"status {status_final} exige data de inicio da execucao"
        if not fim_execucao:
            return f"status {status_final} exige data de fim da execucao"

    return None


def aplicar_edicao_lote_os(ordem, alteracoes: dict) -> None:
    for campo, valor in alteracoes.items():
        if campo == "status":
            ordem.status = normalizar_status_os(valor)
        elif campo in CAMPOS_TEXTO_EDICAO_LOTE:
            setattr(ordem, campo, (str(valor).strip() or None) if valor else None)
        else:
            setattr(ordem, campo, valor)


def _item_edicao_lote(ordem, erro: str | None = None) -> dict:
    return {
        "id_os": ordem.id_os,
        "numero_os": ordem.numero_os,
        "status": ordem.status,
        "data_abertura_ss": ordem.data_abertura_ss,
        "data_inicio_programado": ordem.data_inicio_programado,
        "data_fim_programado": ordem.data_fim_programado,
        "data_inicio_execucao": ordem.data_inicio_execucao,
        "data_fim_execucao": ordem.data_fim_execucao,
        "prioridade": ordem.prioridade,
        "responsavel": ordem.responsavel,
        "substituto": ordem.substituto,
        "centro_custos": ordem.centro_custos,
        "responsavel_manutencao": ordem.responsavel_manutencao,
        "responsavel_operacao": ordem.responsavel_operacao,
        "erro": erro,
    }


@router.post("/lote-edicao", response_model=OrdemServicoEdicaoLoteResponse)
def editar_os_lote(
    payload: OrdemServicoEdicaoLote,
    db: Session = Depends(get_db),
    usuario=Depends(require_roles("admin", "mantenedor")),
):
    """Edita status/datas de varias OS de uma vez.

    Aplica somente os campos enviados. OS com dados invalidos sao ignoradas e
    devolvidas em ``erros``; as demais sao gravadas na mesma transacao.
    """
    garantir_colunas_os(db)

    alteracoes = campos_edicao_lote(payload)
    if not alteracoes:
        raise HTTPException(
            status_code=400,
            detail="Informe ao menos um campo para alterar.",
        )

    ids = list(dict.fromkeys(int(id_os) for id_os in payload.ids_os))
    ordens = (
        db.query(OS_models.OrdemServico)
        .filter(OS_models.OrdemServico.id_os.in_(ids))
        .all()
    )
    por_id = {ordem.id_os: ordem for ordem in ordens}
    editor = getattr(usuario, "nome", None) or getattr(usuario, "email", None)

    atualizados = []
    erros = []

    for id_os in ids:
        ordem = por_id.get(id_os)
        if not ordem:
            erros.append(
                {
                    "id_os": id_os,
                    "numero_os": f"#{id_os}",
                    "erro": "OS nao encontrada",
                }
            )
            continue

        erro = validar_edicao_lote_os(ordem, alteracoes)
        if erro:
            erros.append(_item_edicao_lote(ordem, erro))
            continue

        aplicar_edicao_lote_os(ordem, alteracoes)
        if editor:
            ordem.editado_por = editor
        atualizados.append(ordem)

    if atualizados:
        try:
            for ordem in atualizados:
                if ordem.numero_ss and normalizar_status_os(ordem.status) in {
                    "ENCERRADA",
                    "CONCLUIDA",
                }:
                    ss_vinculada = (
                        db.query(SolicitacaoServico)
                        .filter(SolicitacaoServico.numero_ss == ordem.numero_ss)
                        .first()
                    )
                    if ss_vinculada:
                        ss_vinculada.status = "ENCERRADA"
                        ss_vinculada.numero_os = ordem.numero_os
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            raise HTTPException(
                status_code=500,
                detail=str(getattr(exc, "orig", exc)),
            )

        try:
            for ordem in atualizados:
                if normalizar_status_os(ordem.status) in {"ENCERRADA", "CONCLUIDA"}:
                    avancar_execucoes_plano_por_os(
                        db, ordem, ordem.data_fim_execucao
                    )
            db.commit()
        except SQLAlchemyError:
            db.rollback()

        for ordem in atualizados:
            db.refresh(ordem)

    return {
        "mensagem": (
            f"{len(atualizados)} OS atualizada(s) em lote"
            if atualizados
            else "Nenhuma OS foi atualizada"
        ),
        "total_solicitado": len(ids),
        "total_atualizado": len(atualizados),
        "total_com_erro": len(erros),
        "atualizados": [_item_edicao_lote(ordem) for ordem in atualizados],
        "erros": erros,
    }


@router.post("/copiar-lote", response_model=OrdemServicoCopiarLoteResponse)
def copiar_os_lote(
    payload: OrdemServicoCopiarLote,
    db: Session = Depends(get_db),
    usuario=Depends(require_roles("admin", "mantenedor")),
):
    """Cria uma copia (nova OS) para cada OS selecionada.

    Preserva identificacao/localizacao/descricao/causas/controle e reinicia
    status (ABERTA), datas, numeros de SS/SI e vinculos de plano. Gera novo
    numero de OS/APR e cria a frente de servico correspondente.
    """
    garantir_colunas_os(db)

    ids = list(dict.fromkeys(int(id_os) for id_os in payload.ids_os))
    ordens = db.query(OrdemServico).filter(OrdemServico.id_os.in_(ids)).all()
    por_id = {ordem.id_os: ordem for ordem in ordens}

    editor = getattr(usuario, "nome", None) or getattr(usuario, "email", None)

    criadas: list[dict] = []
    erros: list[dict] = []

    try:
        for id_os in ids:
            origem = por_id.get(id_os)
            if not origem:
                erros.append(
                    {"id_os": id_os, "numero_os": f"#{id_os}", "erro": "OS nao encontrada"}
                )
                continue

            sub = (
                db.query(Subestacao)
                .filter(Subestacao.id_subestacao == origem.id_subestacao)
                .first()
            )
            if not sub:
                erros.append(
                    {
                        "id_os": id_os,
                        "numero_os": origem.numero_os,
                        "erro": "Subestacao da OS nao encontrada",
                    }
                )
                continue

            sigla = obter_sigla_subestacao(sub)
            numero_os, numero_apr = gerar_numero_os(db, sigla)

            copia = OrdemServico(
                numero_os=numero_os,
                numero_apr=numero_apr,
                numero_si=None,
                numero_ss=None,
                id_subestacao=origem.id_subestacao,
                id_ativo=origem.id_ativo,
                id_grupo_ativo=origem.id_grupo_ativo,
                id_funcao_operacao=origem.id_funcao_operacao,
                escopo_ativo=origem.escopo_ativo,
                id_plano_manutencao=None,
                id_plano_item=None,
                id_plano_execucao=None,
                id_frente_servico=None,
                origem="COPIA",
                especie=origem.especie,
                instalacao=origem.instalacao,
                localizacao=origem.localizacao,
                complemento=origem.complemento,
                origens=origem.origens,
                defeito=origem.defeito,
                esquema_servicos=origem.esquema_servicos,
                descricao_servicos=origem.descricao_servicos,
                observacoes=origem.observacoes,
                causa_primaria=origem.causa_primaria,
                causa_secundaria=origem.causa_secundaria,
                prioridade=origem.prioridade or "NIVEL_3",
                responsavel=origem.responsavel,
                responsavel_manutencao=origem.responsavel_manutencao,
                responsavel_operacao=origem.responsavel_operacao,
                substituto=origem.substituto,
                centro_custos=origem.centro_custos,
                status="ABERTA",
                emissor=editor,
                editado_por=None,
                data_abertura_ss=None,
                data_inicio_programado=None,
                data_fim_programado=None,
                data_inicio_execucao=None,
                data_fim_execucao=None,
            )

            db.add(copia)
            db.flush()
            criar_frente_para_ordens(
                db,
                [copia],
                origem="COPIA",
                numero_apr=numero_apr,
                usuario=editor,
            )

            criadas.append(
                {
                    "id_os": copia.id_os,
                    "numero_os": copia.numero_os,
                    "numero_apr": copia.numero_apr,
                    "codigo_ativo": origem.codigo_ativo,
                }
            )

        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=str(getattr(exc, "orig", exc)),
        )

    return {
        "mensagem": (
            f"{len(criadas)} OS copiada(s)" if criadas else "Nenhuma OS foi copiada"
        ),
        "total_solicitado": len(ids),
        "total_criadas": len(criadas),
        "total_com_erro": len(erros),
        "criadas": criadas,
        "erros": erros,
    }


@router.post("/lote-por-tipo-ativo", response_model=List[OrdemServicoResponse])
def criar_os_lote_por_tipo_ativo(
    payload: OrdemServicoCreateLote,
    db: Session = Depends(get_db),
):
    garantir_colunas_os(db)
    # ====================== 1. VALIDAÇÃO E BUSCA DA SUBESTAÇÃO ======================
    if not payload.id_subestacao:
        raise HTTPException(status_code=400, detail="id_subestacao é obrigatório")

    subestacao = db.query(Subestacao).filter(
        Subestacao.id_subestacao == payload.id_subestacao
    ).first()

    if not subestacao:
        raise HTTPException(status_code=400, detail="Subestação inválida")

    instalacao_nome = subestacao.nome   # ← Aqui pegamos o nome real da subestação

    codigo_ativo_filtro = str(payload.codigo_ativo or "").strip()
    if not payload.id_tipo_ativo and not codigo_ativo_filtro:
        raise HTTPException(
            status_code=400,
            detail="Informe id_tipo_ativo ou codigo_ativo para gerar OS em lote.",
        )

    # ====================== 2. BUSCAR ATIVOS ======================
    # Ativos desativados/sucata nao recebem OS: continuam apenas no
    # historico das ordens antigas.
    query_ativos = db.query(Ativo).filter(
        Ativo.id_subestacao == payload.id_subestacao,
        func.upper(func.coalesce(Ativo.status, "EM_OPERACAO")).notin_(("DESATIVADO", "SUCATA")),
    )

    if payload.id_tipo_ativo:
        query_ativos = query_ativos.filter(Ativo.id_tipo_ativo == payload.id_tipo_ativo)

    if codigo_ativo_filtro:
        query_ativos = query_ativos.filter(
            text("UPPER(TRIM(codigo_ativo)) = UPPER(TRIM(:codigo_ativo))")
        ).params(codigo_ativo=codigo_ativo_filtro)

    ativos = query_ativos.all()

    if codigo_ativo_filtro:
        fases_desejadas = {"AZ", "BR", "VM", "TRIFASICO", "TRIFASICA"}
        if payload.incluir_reserva:
            fases_desejadas.update({"RES", "RESERVA"})

        ativos = [
            ativo
            for ativo in ativos
            if str(ativo.fase or "").strip().upper() in fases_desejadas
        ]

    if not ativos:
        raise HTTPException(
            status_code=404,
            detail="Nenhum ativo encontrado para esse tipo na subestação."
        )


 
    sigla = obter_sigla_subestacao(subestacao)
    


    # ====================== 3. ORDENAÇÃO CORRETA ======================
    ativos.sort(key=chave_ordenacao_ativo)

    # ====================== 4. GERAÇÃO DO NÚMERO OS ======================
 
   # 🔹 Validar Ativo
    ativo = None
    codigo_ativo = None

   

    payload.numero_os, payload.numero_apr = gerar_numero_os(db, sigla)
    
  

    padrao = r"^(.*-)(\d+)-(\d{4})$"
    match = re.match(padrao, payload.numero_os.strip())
    match2 = re.match(padrao, payload.numero_apr.strip())
    if not match:
        raise HTTPException(
            status_code=400,
            detail="Formato inválido. Use: OS-RTV-BJD-0168-2026"
        )

    prefixo = match.group(1)
    prefixo2 = match2.group(1)

    numero_base = int(match.group(2))
    ano = match.group(3)
    padding = len(match.group(2))

    ordens_criadas = []
    

    # ====================== 5. CRIAR AS OS ======================
    for index, ativo in enumerate(ativos):
        numero_atual = numero_base + index
        numero_formatado = str(numero_atual).zfill(padding)

        numero_os_base = f"{prefixo}{numero_formatado}-{ano}"
        numero_os_final = numero_os_base
        numero_apr_final = payload.numero_apr

        fase = normalizar_fase_ordenacao(ativo.fase)
        complemento = f"Fase: {fase}"
        local =  f"{ativo.bay}"

        nova_os = OS_models.OrdemServico(
            numero_os=numero_os_final,
            id_subestacao=payload.id_subestacao,
            id_ativo=ativo.id_ativo,
            especie=especie_documento_por_ativo(ativo) or payload.especie or getattr(payload, "tipo_ativo", None),
            numero_si=payload.numero_si,
            numero_apr=numero_apr_final,

            # ✅ CORRIGIDO: Usa o nome da subestação real
            instalacao=instalacao_nome,
            localizacao=local,
            complemento=complemento,

            origens=payload.origens,
            defeito=payload.defeito,
            esquema_servicos=payload.esquema_servicos,
            causa_primaria=payload.causa_primaria,
            causa_secundaria=payload.causa_secundaria,

            prioridade=normalizar_prioridade_operacao(payload.prioridade),
            responsavel=payload.responsavel,
            responsavel_manutencao=payload.responsavel_manutencao,
            responsavel_operacao=payload.responsavel_operacao,
            substituto=payload.substituto,

            data_abertura_ss=payload.data_abertura_ss,
            data_inicio_programado=payload.data_inicio_programado,
            data_fim_programado=payload.data_fim_programado,

            descricao_servicos=payload.descricao_servicos,
            observacoes=payload.observacoes,
            centro_custos=payload.centro_custos or "RIALMA TRANSMISSORA V",
            status=payload.status or "ABERTA",
            emissor=payload.emissor,
        )

        try:
            db.add(nova_os)
            db.flush()

            # Gerar XLSM
            ativo_obj = db.query(Ativo).get(ativo.id_ativo)
            contexto = montar_contexto_os(nova_os, ativo_obj, nova_os.grupo_ativo)

            pasta_saida = "saida"
            os.makedirs(pasta_saida, exist_ok=True)

            caminho_saida = os.path.join(pasta_saida, f"{nome_arquivo_seguro(nova_os.numero_os)}.xlsm")

            gerar_xlsm(
                modelo="modelos/MODELO_OS.xlsx",
                destino=caminho_saida,
                contexto=contexto,
                mapeamento=MAPEAMENTO_CELULAS
            )

            ordens_criadas.append(nova_os)

        except Exception as e:
            db.rollback()
            raise HTTPException(
                status_code=500,
                detail=f"Erro ao criar OS para {ativo.codigo_ativo} - Fase {fase}: {str(e)}"
            )

    criar_frente_para_ordens(
        db,
        ordens_criadas,
        origem="LOTE",
        numero_apr=payload.numero_apr,
        usuario=payload.emissor,
    )
    db.commit()
    return ordens_criadas


from models.plano_manutencao_models import (
    PlanoItem,
    PlanoExecucao,
    PeriodicidadeEnum,
    PlanoManutencao

)

from models.familias_models import (
    TipoAtivo

)


from datetime import datetime, time, timedelta
from dateutil.relativedelta import relativedelta

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from database import get_db




def delta_periodicidade(periodicidade: PeriodicidadeEnum, intervalo: int | None = 1):
    multiplicador = max(intervalo or 1, 1)

    if periodicidade == PeriodicidadeEnum.SEMANAL:
        return relativedelta(weeks=multiplicador)
    if periodicidade == PeriodicidadeEnum.MENSAL:
        return relativedelta(months=multiplicador)
    if periodicidade == PeriodicidadeEnum.BIMESTRAL:
        return relativedelta(months=2 * multiplicador)
    if periodicidade == PeriodicidadeEnum.TRIMESTRAL:
        return relativedelta(months=3 * multiplicador)
    if periodicidade == PeriodicidadeEnum.SEMESTRAL:
        return relativedelta(months=6 * multiplicador)
    if periodicidade == PeriodicidadeEnum.ANUAL:
        return relativedelta(years=multiplicador)
    if periodicidade == PeriodicidadeEnum.TRES_ANOS:
        return relativedelta(years=3 * multiplicador)
    if periodicidade == PeriodicidadeEnum.CINCO_ANOS:
        return relativedelta(years=5 * multiplicador)
    if periodicidade == PeriodicidadeEnum.SEIS_ANOS:
        return relativedelta(years=6 * multiplicador)

    return relativedelta(weeks=multiplicador)


def data_inicial_execucao(item: PlanoItem, hoje: datetime):
    return horario_inicio_plano(item.data_inicio or hoje)


def deve_gerar_os(item: PlanoItem, proxima_execucao: datetime, hoje: datetime):
    antecedencia = max(item.antecedencia or 0, 0)
    data_liberacao = proxima_execucao - timedelta(days=antecedencia)

    return data_liberacao <= hoje


def proxima_data_execucao(item: PlanoItem, data_atual: datetime, hoje: datetime):
    proxima = horario_inicio_plano(data_atual) + delta_periodicidade(item.periodicidade, item.intervalo)

    # A antecedencia define quando a OS pode ser gerada, mas nao deve pular
    # uma recorrencia ao concluir a ordem. A agenda avanca pela data real da
    # baixa e somente salta datas que ja ficaram no passado.
    referencia = horario_inicio_plano(hoje)
    while proxima <= referencia:
        proxima += delta_periodicidade(item.periodicidade, item.intervalo)

    return proxima


def avancar_execucoes_plano_por_os(
    db: Session,
    ordem: OrdemServico,
    data_execucao: datetime | None = None,
):
    if not getattr(ordem, "id_os", None):
        return

    if str(getattr(ordem, "origem", "") or "").strip().upper() != "PLANO_MANUTENCAO":
        return

    coluna_vinculo_existe = db.execute(
        text("SHOW COLUMNS FROM plano_execucao LIKE 'id_os'")
    ).first()
    if not coluna_vinculo_existe:
        return

    data_base = (
        data_execucao
        or ordem.data_fim_execucao
        or ordem.data_inicio_execucao
        or datetime.now()
    )
    execucoes = (
        db.query(PlanoExecucao)
        .filter(PlanoExecucao.id_os == ordem.id_os)
        .all()
    )

    for execucao in execucoes:
        item = execucao.plano_item
        if not item:
            continue

        execucao.ultima_execucao = data_base
        execucao.proxima_execucao = proxima_data_execucao(
            item,
            data_base,
            data_base,
        )
        execucao.id_os = None


def valor_periodicidade(periodicidade: PeriodicidadeEnum):
    return getattr(periodicidade, "value", periodicidade)


def meses_por_periodicidade(periodicidade: PeriodicidadeEnum, intervalo: int | None = 1):
    periodicidade_valor = valor_periodicidade(periodicidade)
    multiplicador = max(intervalo or 1, 1)

    meses_base = {
        "MENSAL": 1,
        "BIMESTRAL": 2,
        "TRIMESTRAL": 3,
        "SEMESTRAL": 6,
        "ANUAL": 12,
        "3_ANOS": 36,
        "5_ANOS": 60,
        "6_ANOS": 72,
    }.get(periodicidade_valor)

    if meses_base is None:
        return None

    return meses_base * multiplicador


def esquema_servico_por_periodicidade(item: PlanoItem):
    periodicidade = valor_periodicidade(item.periodicidade)

    if periodicidade == "SEMANAL":
        return "PREVENTIVA SEMANAL"

    meses = meses_por_periodicidade(item.periodicidade, item.intervalo)
    por_meses = {
        1: "PREVENTIVA MENSAL",
        2: "PREVENTIVA BIMESTRAL",
        3: "PREVENTIVA TRIMESTRAL",
        6: "PREVENTIVA SEMESTRAL",
        12: "PREVENTIVA ANUAL",
        24: "PREVENTIVA BIANUAL",
        36: "PREVENTIVA TRIANUAL",
        60: "PREVENTIVA A 5 ANOS",
        72: "PREVENTIVA A 6 ANOS",
    }

    return por_meses.get(meses, "MANUTENÇÃO PREVENTIVA")


def data_programada_os(execucoes_pendentes: list[tuple[PlanoItem, PlanoExecucao]], hoje: datetime):
    primeira_data_vencida = min(
        horario_inicio_plano(execucao.proxima_execucao or hoje)
        for _, execucao in execucoes_pendentes
    )

    return max(primeira_data_vencida, horario_inicio_plano(hoje))


def montar_previa_os_plano(
    plano: PlanoManutencao,
    tipo: TipoAtivo,
    ativo: Ativo,
    data_programada: datetime,
    esquema_servicos: str,
    execucoes_pendentes: list[tuple[PlanoItem, PlanoExecucao]],
    responsavel: str | None = None,
    substituto: str | None = None,
):
    itens_descricao = "; ".join(
        item.nome_item
        for item, _ in execucoes_pendentes
        if item.nome_item
    )

    return {
        "numero_os": None,
        "numero_apr": None,
        "id_plano_manutencao": plano.id_plano_manutencao,
        "plano": plano.descricao_geral,
        "id_tipo_ativo": tipo.id_tipo_ativo,
        "tipo_ativo": tipo.nome,
        "id_ativo": ativo.id_ativo,
        "id_subestacao": ativo.id_subestacao,
        "subestacao": ativo.subestacao.nome if ativo.subestacao else None,
        "ativo": ativo.codigo_ativo,
        "fase": ativo.fase,
        "bay": ativo.bay,
        "data_programada": data_programada,
        "esquema_servicos": esquema_servicos,
        "descricao_servicos": plano.descricao_geral or "Manutencao preventiva programada",
        "observacoes": (
            f"Itens do plano: {itens_descricao}"
            if itens_descricao
            else "OS gerada automaticamente pelo plano de manutencao."
        ),
        "responsavel": responsavel,
        "substituto": substituto,
        "itens_plano": [
            {
                "id_plano_item": item.id_plano_item,
                "nome_item": item.nome_item,
                "periodicidade": valor_periodicidade(item.periodicidade),
                "proxima_execucao": execucao.proxima_execucao,
            }
            for item, execucao in execucoes_pendentes
        ],
    }


def gerar_os_por_planos_manutencao(
    db: Session,
    hoje: datetime | None = None,
    simular: bool = False,
    os_selecionadas: set[tuple[int, int]] | None = None,
):
    if os_selecionadas is not None and not os_selecionadas:
        raise HTTPException(status_code=400, detail="Selecione ao menos uma OS para gerar.")
    garantir_colunas_os(db)
    hoje = hoje or datetime.now()
    os_criadas = []
    os_previstas = []
    ordens_por_frente = {}
    status_finalizado = {"ENCERRADA", "CONCLUIDA"}

    tipos_ativo = db.query(TipoAtivo).all()

    for tipo in tipos_ativo:
        planos = (
            db.query(PlanoManutencao)
            .filter(PlanoManutencao.id_tipo_ativo == tipo.id_tipo_ativo)
            .all()
        )

        for plano in planos:
            itens_plano = (
                db.query(PlanoItem)
                .filter(PlanoItem.id_plano_manutencao == plano.id_plano_manutencao)
                .all()
            )

            if not itens_plano:
                continue

            # Ativos desativados/sucata nao entram na geracao por planos.
            ativos = (
                db.query(Ativo)
                .filter(
                    Ativo.id_tipo_ativo == tipo.id_tipo_ativo,
                    func.upper(func.coalesce(Ativo.status, "EM_OPERACAO")).notin_(("DESATIVADO", "SUCATA")),
                )
                .all()
            )
            ativos.sort(key=chave_ordenacao_ativo)

            for ativo in ativos:
                # Filtrar antes de criar ou alterar execucoes dos ativos.
                if os_selecionadas is not None and (
                    plano.id_plano_manutencao, ativo.id_ativo
                ) not in os_selecionadas:
                    continue

                os_pendente_do_plano = (
                    db.query(OrdemServico.id_os)
                    .filter(
                        OrdemServico.id_plano_manutencao == plano.id_plano_manutencao,
                        OrdemServico.id_ativo == ativo.id_ativo,
                        ~func.upper(func.trim(func.coalesce(OrdemServico.status, ""))).in_(
                            status_finalizado
                        ),
                    )
                    .first()
                )

                # Uma mesma rotina do plano nao deve gerar OS duplicada para o
                # ativo enquanto a ordem anterior ainda estiver pendente.
                if os_pendente_do_plano:
                    continue

                execucoes_pendentes = []

                for item in itens_plano:
                    execucao = (
                        db.query(PlanoExecucao)
                        .filter(
                            PlanoExecucao.id_plano_item == item.id_plano_item,
                            PlanoExecucao.id_ativo == ativo.id_ativo,
                        )
                        .first()
                    )

                    if not execucao:
                        execucao = PlanoExecucao(
                            id_plano_item=item.id_plano_item,
                            id_ativo=ativo.id_ativo,
                            ultima_execucao=None,
                            proxima_execucao=data_inicial_execucao(item, hoje),
                        )
                        if not simular:
                            db.add(execucao)
                            db.flush()

                    execucao_avaliada = execucao

                    if execucao.id_os:
                        os_vinculada = (
                            db.query(OrdemServico)
                            .filter(OrdemServico.id_os == execucao.id_os)
                            .first()
                        )
                        status_vinculada = str(
                            os_vinculada.status if os_vinculada else ""
                        ).strip().upper()

                        if os_vinculada and status_vinculada in status_finalizado:
                            if simular:
                                data_base = (
                                    os_vinculada.data_fim_execucao
                                    or os_vinculada.data_inicio_execucao
                                    or hoje
                                )
                                execucao_avaliada = PlanoExecucao(
                                    id_plano_item=execucao.id_plano_item,
                                    id_ativo=execucao.id_ativo,
                                    ultima_execucao=data_base,
                                    proxima_execucao=proxima_data_execucao(
                                        item,
                                        data_base,
                                        data_base,
                                    ),
                                )
                            else:
                                avancar_execucoes_plano_por_os(
                                    db,
                                    os_vinculada,
                                    os_vinculada.data_fim_execucao or hoje,
                                )
                                db.flush()
                                execucao_avaliada = execucao

                    if execucao_avaliada.proxima_execucao and not deve_gerar_os(
                        item,
                        execucao_avaliada.proxima_execucao,
                        hoje,
                    ):
                        continue

                    execucoes_pendentes.append((item, execucao_avaliada))

                if not execucoes_pendentes:
                    continue

                data_programada = data_programada_os(execucoes_pendentes, hoje)
                esquema_servicos_plano = esquema_servico_por_periodicidade(
                    execucoes_pendentes[0][0]
                )

                subestacao = (
                    db.query(Subestacao)
                    .filter(Subestacao.id_subestacao == ativo.id_subestacao)
                    .first()
                )

                if not subestacao:
                    continue

                sigla = obter_sigla_subestacao(subestacao)

                ultima_os_com_equipe = (
                    db.query(OrdemServico)
                    .filter(
                        OrdemServico.id_subestacao == ativo.id_subestacao,
                        OrdemServico.responsavel.isnot(None),
                        OrdemServico.responsavel != "",
                        OrdemServico.substituto.isnot(None),
                        OrdemServico.substituto != "",
                    )
                    .order_by(
                        OrdemServico.criado_em.desc(),
                        OrdemServico.id_os.desc(),
                    )
                    .first()
                )

                if simular:
                    os_previstas.append(
                        montar_previa_os_plano(
                            plano,
                            tipo,
                            ativo,
                            data_programada,
                            esquema_servicos_plano,
                            execucoes_pendentes,
                            ultima_os_com_equipe.responsavel if ultima_os_com_equipe else None,
                            ultima_os_com_equipe.substituto if ultima_os_com_equipe else None,
                        )
                    )
                    continue

                numero_os, numero_apr = gerar_numero_os(db, sigla)

                itens_descricao = "; ".join(
                    item.nome_item
                    for item, _ in execucoes_pendentes
                    if item.nome_item
                )
                emissor_plano = (
                    f"Plano #{plano.id_plano_manutencao} - "
                    f"{tipo.nome or plano.descricao_geral or 'Manutencao preventiva'}"
                )

                nova_os = OrdemServico(
                    numero_os=numero_os,
                    numero_apr=numero_apr,
                    id_subestacao=ativo.id_subestacao,
                    id_ativo=ativo.id_ativo,
                    id_plano_manutencao=plano.id_plano_manutencao,
                    id_plano_item=execucoes_pendentes[0][0].id_plano_item,
                    id_plano_execucao=execucoes_pendentes[0][1].id_execucao,
                    origem="PLANO_MANUTENCAO",
                    especie=especie_documento_por_ativo(ativo),
                    instalacao=subestacao.nome,
                    localizacao=ativo.bay,
                    complemento=ativo.fase,
                    origens="PLANO DE MANUTENCAO",
                    defeito="MANUTENCAO PREVENTIVA PROGRAMADA",
                    esquema_servicos=esquema_servicos_plano,
                    descricao_servicos=plano.descricao_geral or "Manutencao preventiva programada",
                    observacoes=(
                        f"Itens do plano: {itens_descricao}"
                        if itens_descricao
                        else "OS gerada automaticamente pelo plano de manutencao."
                    ),
                    causa_primaria="PLANO DE MANUTENCAO",
                    causa_secundaria="EXECUCAO PROGRAMADA",
                    emissor=emissor_plano,
                    data_inicio_programado=data_programada,
                    data_fim_programado=data_programada,
                    responsavel=ultima_os_com_equipe.responsavel if ultima_os_com_equipe else None,
                    substituto=ultima_os_com_equipe.substituto if ultima_os_com_equipe else None,
                    prioridade="NIVEL_3",
                    status="ABERTA",
                )

                db.add(nova_os)
                db.flush()

                chave_frente = (
                    plano.id_plano_manutencao,
                    tipo.id_tipo_ativo,
                    ativo.id_subestacao,
                    data_programada.date() if data_programada else None,
                    esquema_servicos_plano,
                    plano.descricao_geral,
                )
                ordens_por_frente.setdefault(chave_frente, []).append(nova_os)

                # A execução permanece vinculada à OS enquanto ela estiver pendente.
                # O ciclo e a próxima data avançam somente no encerramento da ordem.
                for _, execucao in execucoes_pendentes:
                    execucao.id_os = nova_os.id_os

                os_criadas.append({
                    "numero_os": numero_os,
                    "ativo": ativo.codigo_ativo,
                    "itens_plano": [
                        {
                            "nome_item": item.nome_item,
                            "periodicidade": valor_periodicidade(item.periodicidade),
                        }
                        for item, _ in execucoes_pendentes
                    ],
                    "responsavel": nova_os.responsavel,
                    "substituto": nova_os.substituto,
                })

    if simular:
        db.rollback()
    else:
        for ordens_frente in ordens_por_frente.values():
            numero_apr_frente = ordens_frente[0].numero_apr if ordens_frente else None
            criar_frente_para_ordens(
                db,
                ordens_frente,
                origem="PLANO_MANUTENCAO",
                numero_apr=numero_apr_frente,
                usuario=ordens_frente[0].emissor if ordens_frente else None,
            )
        db.commit()

    resposta = {
        "mensagem": (
            "Simulacao de OS preventivas concluida"
            if simular
            else "OS preventivas geradas com sucesso"
        ),
        "simulacao": simular,
        "data_referencia": hoje,
        "total_os": len(os_previstas if simular else os_criadas),
    }

    if simular:
        resposta["os_previstas"] = os_previstas
    else:
        resposta["os_criadas"] = os_criadas

    return resposta


def _erro_geracao_os(exc: Exception):
    mensagem = str(exc) or exc.__class__.__name__
    return HTTPException(
        status_code=500,
        detail=f"Erro ao gerar OS por plano: {mensagem}",
    )


@router.post("/gerar-os-planos")
def gerar_os_planos(
    payload: GerarOsPlanosRequest | None = None,
    db: Session = Depends(get_db),
):
    try:
        return gerar_os_por_planos_manutencao(
            db,
            hoje=payload.data_simulacao if payload else None,
            simular=payload.simular if payload else False,
            os_selecionadas=(
                {(os.id_plano_manutencao, os.id_ativo) for os in payload.os_selecionadas}
                if payload and payload.os_selecionadas is not None else None
            ),
        )
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise _erro_geracao_os(exc)


@router.post("/gerar-os-semanal")
def gerar_os_semanal(
    payload: GerarOsPlanosRequest | None = None,
    db: Session = Depends(get_db),
):
    try:
        return gerar_os_por_planos_manutencao(
            db,
            hoje=payload.data_simulacao if payload else None,
            simular=payload.simular if payload else False,
            os_selecionadas=(
                {(os.id_plano_manutencao, os.id_ativo) for os in payload.os_selecionadas}
                if payload and payload.os_selecionadas is not None else None
            ),
        )
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise _erro_geracao_os(exc)
