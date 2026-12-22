from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from database import SessionLocal, engine
from dotenv import load_dotenv
import os
from SS import solicitacao_servico
from SI import solicitcao_intervencao
from OS import ordem_de_servico
from OS import dashboard_corretivas
from OS import validacao_importacao
from LR import livro_registro
from familias import familias
from Instalacao import instalacao
from plano_manutencao import plano_manutencao
from plano_manutencao import simulacao_anual
from plano_manutencao import dashboard_inspecoes
from plano_manutencao import inspecoes
from RDO import rdo
from Sobreaviso import sobreaviso
from funcao_operacao import funcao_operacao
from auth import auth
from analytics import analytics
from problemas_tipicos import routes as problemas_tipicos_routes
from problemas_tipicos import migracoes as problemas_tipicos_migracoes
from consulta_operacional import routes as consulta_operacional_routes
from consulta_operacional import migracoes as consulta_operacional_migracoes
from relatorio_manutencao import routes as relatorio_manutencao_routes
from relatorio_manutencao import analysis_routes as relatorio_manutencao_analysis_routes
from relatorio_manutencao import models as relatorio_manutencao_models
from models import problemas_tipicos_models
import downloads
import sync
import auditoria_semanal
from database import Base, engine
from ATIVO import ativos
from ATIVO.grupos_ativos import garantir_estrutura_grupo_ativo, sincronizar_grupos_ativos
from sqlalchemy import inspect, text
from models import rdo_models
from models import APR_models
from models import fo
from models import planning_resource_models
from csd_monitor.database.models import Base as CsdBase
from csd_monitor import routes as csd_monitor_routes
from engenharia_protecao import routes as engenharia_protecao_routes
from engenharia_protecao import migracoes as engenharia_protecao_migracoes
from UNIFILAR import routes as unifilar_routes
from UNIFILAR import migracoes as unifilar_migracoes
from engenharia_protecao.audit import EngenhariaProtecaoAuditMiddleware



load_dotenv()

app = FastAPI(title="ManutenÃ§Ã£o de SubestaÃ§Ãµes")
app.add_middleware(EngenhariaProtecaoAuditMiddleware)

Base.metadata.create_all(bind=engine)
CsdBase.metadata.create_all(bind=engine)

# Compatibilidade com bancos criados antes dos campos complementares dos relatórios.
if inspect(engine).has_table("relatorio_manutencao"):
    colunas_relatorio = {coluna["name"] for coluna in inspect(engine).get_columns("relatorio_manutencao")}
    colunas_pendentes = {
        "id_usuario_edicao": "INT NULL",
        "hora_inicio": "VARCHAR(10) NULL", "hora_fim": "VARCHAR(10) NULL",
        "temperatura_inicio": "VARCHAR(20) NULL", "temperatura_fim": "VARCHAR(20) NULL",
        "frequencia_inicio": "VARCHAR(20) NULL", "frequencia_fim": "VARCHAR(20) NULL",
        "tensao_inicio": "VARCHAR(20) NULL", "tensao_fim": "VARCHAR(20) NULL",
        "texto_introducao": "TEXT NULL", "corpo_tecnico_json": "TEXT NULL",
        "numero_os": "VARCHAR(500) NULL", "numero_apr": "VARCHAR(500) NULL",
        "periodo_capa": "VARCHAR(100) NULL", "concessao": "VARCHAR(255) NULL",
    }
    with engine.begin() as conexao:
        for nome_coluna, definicao in colunas_pendentes.items():
            if nome_coluna not in colunas_relatorio:
                conexao.execute(text(f"ALTER TABLE relatorio_manutencao ADD COLUMN {nome_coluna} {definicao}"))
        # Um relatorio pode reunir dezenas de OS/APR; bases antigas criaram
        # essas colunas como VARCHAR(100) e o upload falhava com
        # "Data too long for column 'numero_os'". Amplia para 500 (idempotente).
        for nome_coluna in ("numero_os", "numero_apr"):
            tamanho = conexao.execute(
                text(
                    "SELECT CHARACTER_MAXIMUM_LENGTH FROM information_schema.columns "
                    "WHERE table_schema = database() AND table_name = 'relatorio_manutencao' "
                    "AND column_name = :nome"
                ),
                {"nome": nome_coluna},
            ).scalar()
            if tamanho is not None and int(tamanho) < 500:
                conexao.execute(
                    text(
                        f"ALTER TABLE relatorio_manutencao "
                        f"MODIFY COLUMN {nome_coluna} VARCHAR(500) NULL"
                    )
                )

db = SessionLocal()
try:
    auth.garantir_colunas_usuarios(db)
    instalacao.garantir_coluna_tipo_instalacao(db)
    ordem_de_servico.garantir_colunas_os(db)
    garantir_estrutura_grupo_ativo(db)
    sincronizar_grupos_ativos(db)
    solicitacao_servico.garantir_colunas_ss(db)
    solicitcao_intervencao.garantir_colunas_si(db)
    solicitcao_intervencao.garantir_tabela_liberacoes_si(db)
    solicitcao_intervencao.garantir_estrutura_fluxo_si(db)
    ativos.garantir_colunas_torre(db)
    funcao_operacao.service.garantir_estrutura_funcao_operacao(db)
    engenharia_protecao_routes.garantir_catalogo_funcoes_ansi(db)
    engenharia_protecao_migracoes.aplicar_migracoes(db)
    problemas_tipicos_migracoes.aplicar_migracoes(db)
    unifilar_migracoes.aplicar_migracoes(db)
    consulta_operacional_migracoes.aplicar_migracoes(db)
    inspecoes.garantir_colunas_inspecao(db)
    coluna_numero_ss_os = db.execute(
        text("SHOW COLUMNS FROM ordem_servico LIKE 'numero_ss'")
    ).first()
    if not coluna_numero_ss_os:
        db.execute(text("ALTER TABLE ordem_servico ADD COLUMN numero_ss VARCHAR(30) NULL"))
    coluna_numero_os_ss = db.execute(
        text("SHOW COLUMNS FROM solicitacao_servico LIKE 'numero_os'")
    ).first()
    if not coluna_numero_os_ss:
        db.execute(text("ALTER TABLE solicitacao_servico ADD COLUMN numero_os VARCHAR(30) NULL"))

    colunas_ordem_servico_plano = {
        "id_plano_manutencao": "INT NULL",
        "id_plano_item": "INT NULL",
        "id_plano_execucao": "INT NULL",
        "origem": "VARCHAR(50) NULL",
    }
    for coluna, definicao in colunas_ordem_servico_plano.items():
        existe = db.execute(
            text("SHOW COLUMNS FROM ordem_servico LIKE :coluna"),
            {"coluna": coluna},
        ).first()
        if not existe:
            db.execute(text(f"ALTER TABLE ordem_servico ADD COLUMN {coluna} {definicao}"))

    coluna_execucao_os = db.execute(
        text("SHOW COLUMNS FROM plano_execucao LIKE 'id_os'")
    ).first()
    if not coluna_execucao_os:
        db.execute(text("ALTER TABLE plano_execucao ADD COLUMN id_os INT NULL"))

    try:
        sobreaviso.sincronizar_colaboradores_usuarios(db)
    except Exception as exc:
        print("Falha ao sincronizar colaboradores de sobreaviso:", exc)

    db.commit()
finally:
    db.close()



# CORS â€” TEM QUE VIR ANTES DAS ROTAS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"])

app.include_router(solicitacao_servico.router)
app.include_router(auth.router)
app.include_router(dashboard_corretivas.router)
app.include_router(ordem_de_servico.router)
app.include_router(validacao_importacao.router)
app.include_router(familias.router)
app.include_router(funcao_operacao.router)
app.include_router(instalacao.router)
app.include_router(simulacao_anual.router)
app.include_router(plano_manutencao.router)
app.include_router(dashboard_inspecoes.router)
app.include_router(inspecoes.router)
app.include_router(ativos.router)
app.include_router(solicitcao_intervencao.router)
app.include_router(livro_registro.router)
app.include_router(rdo.router)
app.include_router(sobreaviso.router)
app.include_router(downloads.router)
app.include_router(sync.router)
app.include_router(auditoria_semanal.router)
app.include_router(analytics.router)
app.include_router(analytics.recursos_router)
app.include_router(problemas_tipicos_routes.router)
app.include_router(relatorio_manutencao_analysis_routes.router)
app.include_router(relatorio_manutencao_routes.router)
app.include_router(csd_monitor_routes.router)
app.include_router(engenharia_protecao_routes.router)
app.include_router(unifilar_routes.router)
app.include_router(consulta_operacional_routes.router)







GOOGLE_CLIENT_ID =  os.getenv("CLIENT_ID")


