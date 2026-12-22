"""Importa documentos operacionais em PDF para a Central de Consulta Operacional.

Uso:
    python -m scripts.seed_consulta_operacional
    python -m scripts.seed_consulta_operacional --pasta "C:\\caminho\\dos\\pdfs"
    python -m scripts.seed_consulta_operacional --atualizar
    python -m scripts.seed_consulta_operacional --dry-run

O script é idempotente: usa o código documental como chave natural e, por
padrão, ignora documentos já cadastrados. O texto integral de cada PDF é
extraído (PyMuPDF) e armazenado em ``conteudo_rag`` para busca global e para a
futura camada de RAG. Nenhum conteúdo de manobra é inventado: títulos,
revisões, vigências e descrições são extraídos dos próprios documentos.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

import scripts._bootstrap  # noqa: E402,F401  (carrega todos os modelos ORM)
from database import SessionLocal  # noqa: E402
from consulta_operacional import catalogo, migracoes, service  # noqa: E402
from consulta_operacional.models import ConsultaDocumento  # noqa: E402
from models.auth_models import Usuario  # noqa: E402
from models.instalacao_models import Subestacao  # noqa: E402

LOGGER = logging.getLogger("seed.consulta_operacional")

PASTA_PADRAO = Path(
    r"C:\Users\vinig\Downloads\ESTUDOS-RIALMA"
)

TODAS_ATIVAS = "*"

# Metadados conferidos diretamente na capa/índice de cada PDF oficial do ONS.
DOCUMENTOS = [
    {
        "arquivo": "CD-CT.NE.5NE.01_Rev.50.pdf",
        "codigo": "CD-CT.NE.5NE.01",
        "titulo": "Cadastro de Dados Operacionais de Equipamentos da Área 500 kV da Região Nordeste",
        "categoria": "PROCEDIMENTO_REDE_ONS",
        "orgao_emissor": "ONS",
        "revisao": "50",
        "data_publicacao": "2026-11-24",
        "vigencia_inicio": "2026-11-24",
        "tema": None,
        "instalacoes": [
            "SE BJD",
            "SE GOR",
            "SE JAB",
            "LT BJD-JAB C1",
            "LT BJD-JAB C2",
            "LT GOR-BJD C2",
            "LT GOR-BJD C3",
        ],
        "palavras_chave": [
            "ONS",
            "MPO Módulo 5",
            "Submódulo 5.11",
            "Cadastro de Dados Operacionais",
            "Equipamentos 500 kV",
            "Região Nordeste",
            "BJD",
            "GOR",
            "JAB",
        ],
        "descricao": (
            "Instrução de Operação do Manual de Procedimentos da Operação "
            "(Módulo 5 – Submódulo 5.11) do ONS contendo o cadastro de dados "
            "operacionais dos equipamentos da área de 500 kV da Região Nordeste. "
            "Revisão 50, vigência a partir de 24/11/2026; incorpora as MOP/ONS "
            "136-S/2026, 395-R/2026, 423-R/2026 e 450-R/2026."
        ),
    },
    {
        "arquivo": "CD-CT.SENE.01_Rev.38.pdf",
        "codigo": "CD-CT.SENE.01",
        "titulo": "Cadastro de Dados Operacionais de Equipamentos da Interligação Sudeste / Nordeste",
        "categoria": "PROCEDIMENTO_REDE_ONS",
        "orgao_emissor": "ONS",
        "revisao": "38",
        "data_publicacao": "2026-11-06",
        "vigencia_inicio": "2026-11-06",
        "tema": None,
        "instalacoes": [
            "SE BJD",
            "SE JAB",
            "LT BJD-JAB C1",
            "LT BJD-JAB C2",
        ],
        "palavras_chave": [
            "ONS",
            "MPO Módulo 5",
            "Submódulo 5.11",
            "Interligação Sudeste/Nordeste",
            "SENE",
            "Dados Operacionais",
            "BJD",
            "JAB",
        ],
        "descricao": (
            "Instrução de Operação do Manual de Procedimentos da Operação "
            "(Módulo 5 – Submódulo 5.11) do ONS com o cadastro de dados "
            "operacionais dos equipamentos da Interligação Sudeste/Nordeste. "
            "Revisão 38, vigência a partir de 06/11/2026; adiciona os dados "
            "operacionais das LTs Bom Jesus da Lapa II / Jaíba C1 e C2 e "
            "atualiza a lista de distribuição."
        ),
    },
    {
        "arquivo": "IO-OI.NE.BJD_Rev.28.pdf",
        "codigo": "IO-OI.NE.BJD",
        "titulo": "Procedimentos Sistêmicos para a Operação da SE Bom Jesus da Lapa II",
        "categoria": "INSTRUCAO_OPERACAO",
        "orgao_emissor": "ONS",
        "revisao": "28",
        "data_publicacao": "2026-11-06",
        "vigencia_inicio": "2026-11-06",
        "tema": None,
        "instalacoes": [
            "SE BJD",
            "LT BJD-JAB C1",
            "LT BJD-JAB C2",
            "LT GOR-BJD C2",
            "LT GOR-BJD C3",
        ],
        "palavras_chave": [
            "ONS",
            "MPO Módulo 5",
            "Submódulo 5.12",
            "Instrução de Operação",
            "Procedimentos Sistêmicos",
            "SE Bom Jesus da Lapa II",
            "BJD",
        ],
        "descricao": (
            "Instrução de Operação para Procedimentos Sistêmicos da Instalação "
            "(Módulo 5 – Submódulo 5.12) do ONS para a SE Bom Jesus da Lapa II. "
            "Revisão 28, vigência a partir de 06/11/2026; adequação à IO-OI.BR "
            "– Procedimentos Sistêmicos para a Operação das Instalações e "
            "entrada em operação das LTs 500 kV Bom Jesus da Lapa II / Jaíba "
            "– C1(L5) e C2(L6)."
        ),
    },
    {
        "arquivo": "IO-OI.NE.GOR_Rev.22.pdf",
        "codigo": "IO-OI.NE.GOR",
        "titulo": "Procedimentos Sistêmicos para a Operação da SE Gentio do Ouro II",
        "categoria": "INSTRUCAO_OPERACAO",
        "orgao_emissor": "ONS",
        "revisao": "22",
        "data_publicacao": "2026-03-25",
        "vigencia_inicio": "2026-03-25",
        "tema": None,
        "instalacoes": [
            "SE GOR",
            "LT GOR-BJD C2",
            "LT GOR-BJD C3",
        ],
        "palavras_chave": [
            "ONS",
            "MPO Módulo 5",
            "Submódulo 5.12",
            "Instrução de Operação",
            "Procedimentos Sistêmicos",
            "SE Gentio do Ouro II",
            "GOR",
        ],
        "descricao": (
            "Instrução de Operação para Procedimentos Sistêmicos da Instalação "
            "(Módulo 5 – Submódulo 5.12) do ONS para a SE Gentio do Ouro II. "
            "Revisão 22, vigência a partir de 25/03/2026; exclusão dos "
            "procedimentos específicos de sincronismo de unidades geradoras e "
            "de energização e desenergização de linhas de transmissão e "
            "equipamentos (subitem 6.2) e adequação dos itens 2.7, 6.1 e 5.3.2."
        ),
    },
    {
        "arquivo": "IO-OI.SE.JAB_Rev.08.pdf",
        "codigo": "IO-OI.SE.JAB",
        "titulo": "Procedimentos Sistêmicos para Operação da SE Jaíba",
        "categoria": "INSTRUCAO_OPERACAO",
        "orgao_emissor": "ONS",
        "revisao": "08",
        "data_publicacao": "2026-11-06",
        "vigencia_inicio": "2026-11-06",
        "tema": None,
        "instalacoes": [
            "SE JAB",
            "LT BJD-JAB C1",
            "LT BJD-JAB C2",
        ],
        "palavras_chave": [
            "ONS",
            "MPO Módulo 5",
            "Submódulo 5.12",
            "Instrução de Operação",
            "Procedimentos Sistêmicos",
            "SE Jaíba",
            "JAB",
        ],
        "descricao": (
            "Instrução de Operação para Procedimentos Sistêmicos da Instalação "
            "(Módulo 5 – Submódulo 5.12) do ONS para a SE Jaíba. Revisão 08, "
            "vigência a partir de 06/11/2026; motivada pela entrada em operação "
            "das LTs 500 kV Bom Jesus da Lapa II / Jaíba – C1 e C2."
        ),
    },
    {
        "arquivo": "RO-EP.BR.01_Rev.51.pdf",
        "codigo": "RO-EP.BR.01",
        "titulo": "Programação de Intervenções",
        "categoria": "ROTINA_OPERACIONAL",
        "orgao_emissor": "ONS",
        "revisao": "51",
        "data_publicacao": "2025-11-24",
        "vigencia_inicio": "2025-11-24",
        "tema": "intervencoes",
        "instalacoes": TODAS_ATIVAS,
        "palavras_chave": [
            "ONS",
            "MPO Módulo 5",
            "Submódulo 5.13",
            "Rotina Operacional",
            "Programação de Intervenções",
            "Desligamento",
            "Intervenção",
        ],
        "descricao": (
            "Rotina Operacional do Manual de Procedimentos da Operação "
            "(Módulo 5 – Submódulo 5.13) do ONS para Programação de "
            "Intervenções. Revisão 51, vigência a partir de 24/11/2025; "
            "atualização dos itens 3.7, 5.2.7, 5.3.3.2, 5.4.1, Anexos 1 e 5 e "
            "inserção do Anexo 7 para o novo processo de Franquia de geração "
            "mínima para priorização de testes."
        ),
    },
]


def _extrair_texto_pdf(caminho: Path) -> str:
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:  # pragma: no cover
        import fitz  # type: ignore
    partes: list[str] = []
    with fitz.open(str(caminho)) as doc:
        for pagina in doc:
            texto = pagina.get_text("text") or ""
            texto = texto.replace("\x00", "")
            texto = re.sub(r"[ \t]+\n", "\n", texto)
            texto = re.sub(r"\n{3,}", "\n\n", texto)
            if texto.strip():
                partes.append(texto.strip())
    return "\n\n".join(partes).strip()


def _resolver_instalacoes(db, nomes: list[str] | str) -> list[int]:
    ativas = db.query(Subestacao).filter(Subestacao.status == "ATIVA").all()
    if nomes == TODAS_ATIVAS:
        return sorted(sub.id_subestacao for sub in ativas)
    mapa = {sub.nome: sub.id_subestacao for sub in ativas}
    ids: list[int] = []
    for nome in nomes:
        if nome not in mapa:
            LOGGER.warning("Instalação não encontrada/ativa: %s", nome)
            continue
        ids.append(mapa[nome])
    return sorted(set(ids))


def _obter_admin(db) -> Usuario:
    admin = (
        db.query(Usuario)
        .filter(Usuario.role == "admin", Usuario.ativo.is_(True))
        .order_by(Usuario.id.asc())
        .first()
    )
    if not admin:
        raise SystemExit("Nenhum usuário admin ativo encontrado para aprovar a carga.")
    return admin


def importar(
    pasta: Path,
    atualizar: bool = False,
    dry_run: bool = False,
) -> None:
    if not pasta.is_dir():
        raise SystemExit(f"Pasta não encontrada: {pasta}")

    db = SessionLocal()
    try:
        migracoes.aplicar_migracoes(db)
        admin = None if dry_run else _obter_admin(db)

        criados = atualizados = ignorados = ausentes = 0
        for meta in DOCUMENTOS:
            caminho_pdf = pasta / meta["arquivo"]
            if not caminho_pdf.is_file():
                LOGGER.warning("PDF ausente: %s", caminho_pdf)
                ausentes += 1
                continue

            existente = (
                db.query(ConsultaDocumento)
                .filter(ConsultaDocumento.codigo == meta["codigo"])
                .first()
            )
            if existente and not atualizar:
                print(f"[ok] já cadastrado: {meta['codigo']}")
                ignorados += 1
                continue

            if dry_run:
                print(
                    f"[dry-run] {'atualizaria' if existente else 'criaria'} "
                    f"{meta['codigo']} — {meta['titulo']}"
                )
                continue

            conteudo_pdf = caminho_pdf.read_bytes()
            texto = _extrair_texto_pdf(caminho_pdf)
            instalacoes_ids = _resolver_instalacoes(db, meta["instalacoes"])
            dados = {
                "codigo": meta["codigo"],
                "titulo": meta["titulo"],
                "categoria": meta["categoria"],
                "orgao_emissor": meta["orgao_emissor"],
                "revisao": meta["revisao"],
                "data_publicacao": meta["data_publicacao"],
                "vigencia_inicio": meta["vigencia_inicio"],
                "vigencia_fim": None,
                "situacao": "VIGENTE",
                "status": "PUBLICADO",
                "tema": meta.get("tema"),
                "descricao": meta["descricao"],
                "palavras_chave": meta["palavras_chave"],
                "url_externa": None,
                "conteudo_rag": texto,
                "permite_rag": True,
                "instalacoes_ids": instalacoes_ids,
            }
            arquivo = (conteudo_pdf, meta["arquivo"], "application/pdf")
            if existente:
                service.atualizar_documento(
                    db, admin, existente.id_documento, dados, arquivo=arquivo
                )
                print(
                    f"[atualizado] {meta['codigo']} (revisão {meta['revisao']}, "
                    f"{len(texto)} caracteres)"
                )
                atualizados += 1
            else:
                doc = service.criar_documento(db, admin, dados, arquivo=arquivo)
                print(
                    f"[criado] {meta['codigo']} (id {doc.id_documento}, "
                    f"revisão {meta['revisao']}, {len(texto)} caracteres)"
                )
                criados += 1

        print(
            f"Resumo: criados={criados}, atualizados={atualizados}, "
            f"ignorados={ignorados}, ausentes={ausentes}"
        )
    finally:
        db.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pasta", type=Path, default=PASTA_PADRAO)
    parser.add_argument("--atualizar", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    importar(args.pasta, atualizar=args.atualizar, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
