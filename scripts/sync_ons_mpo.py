"""Sincroniza documentos normativos do MPO/ONS para a Central de Consulta Operacional.

Uso:
    python -m scripts.sync_ons_mpo --dry-run
    python -m scripts.sync_ons_mpo
    python -m scripts.sync_ons_mpo --atualizar
    python -m scripts.sync_ons_mpo --escopo todos
    python -m scripts.sync_ons_mpo --codigos IO-OI.NE.BRT,RT-OI.BR

Escopos:
    relacionados (padrão) — documentos em que a Rialma consta como agente
        assinante, Instruções de Operação das instalações cadastradas
        (BJD/GOR/JAB/BRT), documentos das áreas 500 kV Nordeste (NE.5NE),
        Interligação Sudeste/Nordeste (SENE) e 500/345 kV Minas Gerais (SE.5MG),
        além de referências técnicas e rotinas de padronização do MPO.
    todos — todo o catálogo normativo vigente do MPO/ONS.

O script consulta o catálogo público do MPO no SharePoint do ONS, baixa os PDFs
oficiais, extrai o texto integral (PyMuPDF) para ``conteudo_rag`` e cadastra os
documentos como PUBLICADOS/VIGENTES. Títulos, revisões, vigências, motivos de
revisão e MOPs alteradoras vêm exclusivamente dos metadados e do próprio PDF do
ONS; nenhum conteúdo de manobra é inventado.

É idempotente: usa o código documental como chave natural e, por padrão, ignora
documentos já cadastrados. Use ``--atualizar`` para sobrescrever os existentes
(gera nova revisão no histórico do ENGVI).
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import unicodedata
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

ONS_BASE_URL = "https://www.ons.org.br"
ONS_API_MPO = f"{ONS_BASE_URL}/_api/web/lists/getbytitle('MPO')/items"

CAMPOS_MPO = (
    "Id,FileRef,FileLeafRef,FileDirRef,Title,MpoSituacao,MpoCodigo,MpoAssunto,"
    "OData__Revision,MpoVigencia,MpoVigenciaProgramada,MpoAgentesAssinantes,"
    "MpoAlteradosPelasMops,MpoMopsCancelar,MpoEvento,Modified"
)
FILTRO_MPO = "startswith(FileRef,'/MPO/Documento Normativo/')"

HEADERS_API = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
    ),
    "Accept": "application/json;odata=verbose",
}
HEADERS_DOWNLOAD = {
    "User-Agent": HEADERS_API["User-Agent"],
    "Accept": "application/pdf,*/*;q=0.8",
}

TODAS_ATIVAS = "*"

# Documentos de referência do MPO que complementam o escopo relacionado.
EXTRAS_RELACIONADOS = frozenset(
    {"RT-OI.BR", "RT-RR.BR", "RO-MP.BR.01", "RO-MP.BR.02"}
)

# Instalações cadastradas no ENGVI (tabela subestacao) e os documentos ONS
# diretamente associados a cada código de instalação.
INSTALACOES_POR_CODIGO_INSTALACAO: dict[str, list[str]] = {
    "BJD": [
        "SE BJD",
        "LT BJD-JAB C1",
        "LT BJD-JAB C2",
        "LT GOR-BJD C2",
        "LT GOR-BJD C3",
    ],
    "GOR": ["SE GOR", "LT GOR-BJD C2", "LT GOR-BJD C3"],
    "JAB": ["SE JAB", "LT BJD-JAB C1", "LT BJD-JAB C2"],
    "BRT": ["SE BRT"],
}

AREA_NORDESTE = [
    "SE BJD",
    "SE GOR",
    "SE JAB",
    "SE BRT",
    "LT GOR-BJD C2",
    "LT GOR-BJD C3",
    "LT BJD-JAB C1",
    "LT BJD-JAB C2",
]
AREA_SENE = ["SE BJD", "SE JAB", "LT BJD-JAB C1", "LT BJD-JAB C2"]

KEYWORDS_AREA = (
    (
        "NE.5NE",
        ["Área 500 kV Nordeste", "Região Nordeste", "Nordeste", "5NE"],
    ),
    (
        "SENE",
        ["Interligação Sudeste/Nordeste", "SENE"],
    ),
    (
        "SE.5MG",
        ["Área 500/345 kV Minas Gerais", "Minas Gerais", "5MG"],
    ),
)

KEYWORDS_INSTALACAO = {
    "BJD": ["SE Bom Jesus da Lapa II", "BJD"],
    "GOR": ["SE Gentio do Ouro II", "GOR"],
    "JAB": ["SE Jaíba", "JAB"],
    "BRT": ["SE Barreiras III", "BRT"],
}

TIPOS_DOCUMENTAIS = {
    "IO": "Instrução de Operação",
    "RO": "Rotina Operacional",
    "CD": "Cadastro de Informações Operacionais",
    "AO": "Ajustamento Operativo",
    "RI": "Regulamento Internacional",
    "RT": "Referência Técnica",
}

MOTIVO_HEADING_RE = re.compile(r"MOTIVOS?\s+DA\s+REVIS[ÃA]O\s*:?\s*", re.IGNORECASE)
MOTIVO_FIM_RE = re.compile(
    r"(?:LISTA\s+DE\s+DISTRIBUI[ÇC][ÃA]O|REFER[ÊE]NCIA\s*:\s*\d+\s*/\s*\d+|"
    r"^\s*[ÍI]NDICE\b)",
    re.IGNORECASE | re.MULTILINE,
)


# ---------------------------------------------------------------------------
# Normalização / parsing (funções puras)
# ---------------------------------------------------------------------------

def normalizar_busca(valor: str | None) -> str:
    texto = unicodedata.normalize("NFKD", valor or "")
    texto = "".join(ch for ch in texto if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", texto).strip().lower()


def normalizar_espacos(valor: str | None) -> str:
    return re.sub(r"\s+", " ", (valor or "").replace("\u00a0", " ")).strip()


def normalizar_codigo(valor: str | None) -> str:
    return normalizar_espacos(valor).replace("–", "-").replace("—", "-")


def codigo_do_item(item: dict) -> str:
    return normalizar_espacos(item.get("MpoCodigo"))


def item_vigente(item: dict) -> bool:
    situacao = normalizar_busca(item.get("MpoSituacao"))
    return situacao in ("", "vigente")


def contem_rialma(agentes: str | None) -> bool:
    return "rialma" in normalizar_busca(agentes)


def item_relacionado(item: dict) -> bool:
    codigo = normalizar_codigo(item.get("MpoCodigo")).upper()
    if not codigo:
        return False
    if contem_rialma(item.get("MpoAgentesAssinantes")):
        return True
    if codigo.endswith((".BJD", ".GOR", ".JAB", ".BRT")):
        return True
    if any(token in codigo for token in ("NE.5NE", "SENE", "SE.5MG")):
        return True
    return codigo in EXTRAS_RELACIONADOS


def selecionar_itens(itens: list[dict], escopo: str = "relacionados") -> list[dict]:
    if escopo not in ("relacionados", "todos"):
        raise ValueError(f"Escopo inválido: {escopo}")
    vistos: set[str] = set()
    selecionados: list[dict] = []
    for item in itens:
        if not item_vigente(item):
            continue
        codigo = codigo_do_item(item)
        if not codigo:
            continue
        arquivo = normalizar_espacos(item.get("FileLeafRef")).lower()
        if arquivo and not arquivo.endswith(".pdf"):
            continue
        chave = codigo.upper()
        if chave in vistos:
            continue
        if escopo == "relacionados" and not item_relacionado(item):
            continue
        vistos.add(chave)
        selecionados.append(item)
    return sorted(selecionados, key=lambda item: codigo_do_item(item).upper())


def prefixo_codigo(codigo: str | None) -> str:
    return re.split(r"[-–—]", normalizar_espacos(codigo), maxsplit=1)[0].strip().upper()


def categoria_documental(codigo: str | None) -> str:
    prefixo = prefixo_codigo(codigo)
    if prefixo == "IO":
        return "INSTRUCAO_OPERACAO"
    if prefixo == "RO":
        return "ROTINA_OPERACIONAL"
    return "PROCEDIMENTO_REDE_ONS"


def tipo_documental(codigo: str | None) -> str:
    return TIPOS_DOCUMENTAIS.get(prefixo_codigo(codigo), "Documento Normativo")


def info_modulo(file_dir_ref: str | None) -> tuple[str | None, str | None]:
    """Retorna (nome do módulo, submódulo) a partir da pasta do documento."""
    partes = [p.strip() for p in (file_dir_ref or "").split("/") if p.strip()]
    pasta = next((p for p in partes if re.match(r"^\d+\.\s", p)), "")
    if not pasta:
        return (None, None)
    match_sm = re.search(r"\s*-\s*SM\s*(\d+(?:\.\d+)?)\s*$", pasta, re.IGNORECASE)
    if match_sm:
        nome = pasta[: match_sm.start()]
        sm = match_sm.group(1)
    else:
        nome = pasta
        sm = None
    nome = re.sub(r"^\d+\.\s*", "", nome).strip()
    return (normalizar_espacos(nome) or None, sm)


def data_do_item(item: dict) -> date | None:
    for campo in ("MpoVigencia", "MpoVigenciaProgramada", "Modified"):
        valor = normalizar_espacos(item.get(campo))
        if not valor:
            continue
        try:
            return date.fromisoformat(valor[:10])
        except ValueError:
            continue
    return None


def lista_mops(item: dict) -> list[str]:
    bruto = normalizar_espacos(item.get("MpoAlteradosPelasMops"))
    if not bruto:
        return []
    vistos: list[str] = []
    for parte in re.split(r"[,;\n]", bruto):
        mop = normalizar_espacos(parte)
        if mop and mop not in vistos:
            vistos.append(mop)
    return vistos


def montar_url_ons(file_ref: str | None) -> str | None:
    """URL pública do arquivo no ONS (segmentos codificados com %2F)."""
    segmentos = [s for s in normalizar_espacos(file_ref).split("/") if s.strip()]
    if not segmentos:
        return None
    codificados = "%2F".join(
        urllib.parse.quote(segmento, safe="") for segmento in segmentos
    )
    return f"{ONS_BASE_URL}/%2F{codificados}"


def instalacoes_do_documento(codigo: str | None) -> list[str] | str:
    """Instalações do ENGVI às quais o documento deve ser vinculado."""
    cod = normalizar_codigo(codigo).upper()
    if not cod:
        return []
    for sufixo, nomes in INSTALACOES_POR_CODIGO_INSTALACAO.items():
        if cod.endswith(f".{sufixo}"):
            return list(nomes)
    if "NE.5NE" in cod:
        return list(AREA_NORDESTE)
    if "SENE" in cod:
        return list(AREA_SENE)
    if "SE.5MG" in cod:
        return []
    if ".BR." in cod or cod.endswith(".BR"):
        return TODAS_ATIVAS
    return []


def inferir_tema(titulo: str, codigo: str | None = None) -> str | None:
    titulo_norm = normalizar_busca(titulo)
    codigo_norm = normalizar_busca(codigo)
    texto = f"{titulo_norm} {codigo_norm}"
    if "desligamento total" in texto:
        return "desligamento_total"
    if "desligamento" in texto and re.search(r"\blinhas?\b|\blts?\b", texto):
        return "desligamento_linhas"
    if "energizacao" in texto:
        return "energizacao_equipamentos"
    if "recomposicao" in texto:
        if any(
            chave in texto
            for chave in ("subestacao", "subestacoes", "instalacao", "instalacoes")
        ) or re.search(r"\bse\b", titulo_norm):
            return "recomposicao_subestacoes"
        if any(chave in texto for chave in ("linha", "linhas", "interligacao")):
            return "recomposicao_linhas"
    if any(
        chave in texto
        for chave in (
            "programacao de intervencoes",
            "programa diario de intervencoes",
            "intervencao",
            "intervencoes",
        )
    ):
        return "intervencoes"
    if any(
        chave in texto
        for chave in (
            "perturbacao",
            "perturbacoes",
            "analise de ocorrencia",
            "analise da operacao",
            "ocorrencias",
            "eventos em instalacoes",
        )
    ):
        return "perturbacoes"
    if any(
        chave in texto
        for chave in (
            "comunicacao",
            "mensagem de texto",
            "interlocutores",
            "teleconferencia",
        )
    ):
        return "comunicacao_operacional"
    return None


def montar_palavras_chave(
    codigo: str,
    modulo: str | None,
    submodulo: str | None,
    agentes: str | None,
) -> list[str]:
    cod = normalizar_codigo(codigo).upper()
    chaves: list[str] = ["ONS", "MPO"]
    if submodulo:
        chaves.extend(["Módulo 5", f"Submódulo {submodulo}"])
    if modulo:
        chaves.append(modulo)
    chaves.append(tipo_documental(codigo))
    for token, rotulos in KEYWORDS_AREA:
        if token in cod:
            chaves.extend(rotulos)
    for sufixo, rotulos in KEYWORDS_INSTALACAO.items():
        if cod.endswith(f".{sufixo}"):
            chaves.extend(rotulos)
    if ".BR." in cod or cod.endswith(".BR"):
        chaves.extend(["Sistema Interligado Nacional", "SIN"])
    if contem_rialma(agentes):
        agentes_norm = normalizar_busca(agentes)
        chaves.append("Rialma V" if "rialma v" in agentes_norm else "Rialma")
    vistas: set[str] = set()
    resultado: list[str] = []
    for chave in chaves:
        limpa = normalizar_espacos(chave)
        if limpa and limpa.lower() not in vistas:
            vistas.add(limpa.lower())
            resultado.append(limpa)
    return resultado


def montar_descricao(
    codigo: str,
    titulo: str,
    revisao: str | None,
    data_ref: date | None,
    modulo: str | None,
    submodulo: str | None,
    mops: list[str],
    motivo: str | None,
) -> str:
    tipo = tipo_documental(codigo)
    cabecalho = f"Documento do Manual de Procedimentos da Operação (MPO) do ONS – {tipo}"
    if submodulo:
        cabecalho += f" (Módulo 5, Submódulo {submodulo})"
    elif modulo:
        cabecalho += f" – {modulo}"
    partes = [f'{cabecalho}: "{titulo}".']
    texto_revisao = f"Revisão {revisao}" if revisao else "Revisão não informada"
    if data_ref:
        texto_revisao += f", vigência a partir de {data_ref.strftime('%d/%m/%Y')}"
    partes.append(texto_revisao + ".")
    if mops:
        partes.append("Alterado pela(s) MOP(s): " + ", ".join(mops) + ".")
    if motivo:
        partes.append("Motivo da revisão: " + motivo)
    return " ".join(partes)


def extrair_motivo_revisao(texto: str | None, limite: int = 900) -> str | None:
    if not texto:
        return None
    recorte = texto[:16000]
    match = MOTIVO_HEADING_RE.search(recorte)
    if match:
        corpo = recorte[match.end():]
    else:
        match = MOTIVO_HEADING_RE.search(texto)
        if not match:
            return None
        corpo = texto[match.end():]
    fim = MOTIVO_FIM_RE.search(corpo)
    if fim:
        corpo = corpo[: fim.start()]
    corpo = corpo.replace("\u00a0", " ")
    for marcador in ("\uf0b7", "•", "●", "▪", "■", "●"):
        corpo = corpo.replace(marcador, "; ")
    corpo = "".join(ch for ch in corpo if not ("\ue000" <= ch <= "\uf8ff"))
    corpo = "".join(ch if (ch.isprintable() or ch in "\n\t") else " " for ch in corpo)
    corpo = re.sub(r"\s+", " ", corpo)
    corpo = re.sub(r"\s+([,;:.])", r"\1", corpo)
    corpo = re.sub(r"([.;:,])\s*;\s*", r"\1 ", corpo)
    corpo = re.sub(r"(;\s*){2,}", "; ", corpo)
    corpo = corpo.strip(" .:;-\t\n")
    if not corpo:
        return None
    if len(corpo) > limite:
        corte = corpo[:limite]
        if " " in corte:
            corte = corte.rsplit(" ", 1)[0]
        corpo = corte.rstrip(" ,;:-.") + "..."
    return corpo


def montar_metadados(item: dict, motivo: str | None = None) -> dict:
    codigo = codigo_do_item(item)
    if not codigo:
        raise ValueError("Item sem MpoCodigo")
    titulo = normalizar_espacos(item.get("MpoAssunto"))
    if not titulo:
        titulo = codigo
    revisao = normalizar_espacos(str(item.get("OData__Revision") or "")) or None
    data_ref = data_do_item(item)
    data_iso = data_ref.isoformat() if data_ref else None
    pasta = item.get("FileDirRef")
    modulo, submodulo = info_modulo(pasta)
    categoria = categoria_documental(codigo)
    mops = lista_mops(item)
    agentes = item.get("MpoAgentesAssinantes")
    descricao = montar_descricao(
        codigo, titulo, revisao, data_ref, modulo, submodulo, mops, motivo
    )
    palavras_chave = montar_palavras_chave(codigo, modulo, submodulo, agentes)
    return {
        "codigo": codigo,
        "titulo": titulo,
        "categoria": categoria,
        "orgao_emissor": "ONS",
        "revisao": revisao,
        "data_publicacao": data_iso,
        "vigencia_inicio": data_iso,
        "vigencia_fim": None,
        "situacao": "VIGENTE",
        "status": "PUBLICADO",
        "tema": inferir_tema(titulo, codigo),
        "descricao": descricao,
        "palavras_chave": palavras_chave,
        "url_externa": montar_url_ons(item.get("FileRef")),
        "permite_rag": True,
        "instalacoes": instalacoes_do_documento(codigo),
        "arquivo_nome_original": (
            normalizar_espacos(item.get("FileLeafRef")) or f"{codigo}.pdf"
        ),
    }


# ---------------------------------------------------------------------------
# Acesso ao ONS
# ---------------------------------------------------------------------------

def buscar_catalogo_ons(timeout: int = 90, tentativas: int = 3) -> list[dict]:
    """Baixa o catálogo normativo vigente do MPO/ONS via REST do SharePoint."""
    import requests

    parametros: dict | None = {
        "$select": CAMPOS_MPO,
        "$filter": FILTRO_MPO,
        "$top": 500,
        "$orderby": "FileRef",
    }
    url: str | None = ONS_API_MPO
    linhas: list[dict] = []
    paginas = 0
    while url:
        paginas += 1
        if paginas > 60:
            raise RuntimeError("Paginação inesperada no catálogo MPO do ONS.")
        resposta = None
        ultimo_erro: Exception | None = None
        for tentativa in range(1, tentativas + 1):
            try:
                resposta = requests.get(
                    url, headers=HEADERS_API, params=parametros, timeout=timeout
                )
                if resposta.status_code == 200:
                    break
                ultimo_erro = RuntimeError(
                    f"HTTP {resposta.status_code} ao consultar o catálogo do ONS"
                )
            except Exception as exc:  # pragma: no cover - falha de rede
                ultimo_erro = exc
            resposta = None
            if tentativa < tentativas:
                time.sleep(1.5 * tentativa)
        if resposta is None or resposta.status_code != 200:
            raise RuntimeError(
                f"Falha ao consultar o catálogo MPO do ONS: {ultimo_erro}"
            )
        payload = resposta.json()
        bloco = payload.get("d") or {}
        linhas.extend(bloco.get("results") or [])
        url = bloco.get("__next")
        parametros = None
    itens: list[dict] = []
    for linha in linhas:
        if not normalizar_espacos(linha.get("MpoAssunto")):
            continue  # pastas e registros sem documento
        if not normalizar_espacos(linha.get("MpoCodigo")):
            continue
        arquivo = normalizar_espacos(linha.get("FileLeafRef")).lower()
        if arquivo and not arquivo.endswith(".pdf"):
            continue
        itens.append(linha)
    return itens


def baixar_pdf_ons(url: str, timeout: int = 120, tentativas: int = 3) -> bytes:
    import requests

    ultimo_erro: Exception | None = None
    for tentativa in range(1, tentativas + 1):
        try:
            resposta = requests.get(url, headers=HEADERS_DOWNLOAD, timeout=timeout)
            if resposta.status_code != 200:
                raise RuntimeError(f"HTTP {resposta.status_code}")
            conteudo = resposta.content
            if not conteudo.startswith(b"%PDF"):
                tipo = resposta.headers.get("content-type", "desconhecido")
                raise RuntimeError(f"a resposta não é um PDF (content-type {tipo})")
            return conteudo
        except Exception as exc:
            ultimo_erro = exc
            if tentativa < tentativas:
                time.sleep(1.5 * tentativa)
    raise RuntimeError(f"falha no download: {ultimo_erro}")


def _extrair_texto_pdf(conteudo: bytes) -> str:
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:  # pragma: no cover
        import fitz  # type: ignore

    partes: list[str] = []
    with fitz.open(stream=conteudo, filetype="pdf") as doc:
        for pagina in doc:
            texto = pagina.get_text("text") or ""
            for marcador in ("\uf0b7", "\uf0a7", "\uf0d8", "\uf0fc"):
                texto = texto.replace(marcador, "• ")
            texto = "".join(
                ch for ch in texto if ch not in "\x00" and not ("\ue000" <= ch <= "\uf8ff")
            )
            texto = texto.replace("\u00a0", " ")
            texto = re.sub(r"[ \t]+\n", "\n", texto)
            texto = re.sub(r"\n{3,}", "\n\n", texto)
            if texto.strip():
                partes.append(texto.strip())
    return "\n\n".join(partes).strip()


# ---------------------------------------------------------------------------
# Importação para o banco do ENGVI
# ---------------------------------------------------------------------------

def _obter_admin(db):
    from models.auth_models import Usuario

    admin = (
        db.query(Usuario)
        .filter(Usuario.role == "admin", Usuario.ativo.is_(True))
        .order_by(Usuario.id.asc())
        .first()
    )
    if not admin:
        raise SystemExit("Nenhum usuário admin ativo encontrado para aprovar a carga.")
    return admin


def _resolver_instalacoes(db, nomes: list[str] | str) -> list[int]:
    from models.instalacao_models import Subestacao

    ativas = db.query(Subestacao).filter(Subestacao.status == "ATIVA").all()
    if nomes == TODAS_ATIVAS:
        return sorted(sub.id_subestacao for sub in ativas)
    mapa = {sub.nome: sub.id_subestacao for sub in ativas}
    ids: list[int] = []
    for nome in nomes:
        if nome not in mapa:
            print(f"[aviso] instalação não encontrada/ativa: {nome}")
            continue
        ids.append(mapa[nome])
    return sorted(set(ids))


def _lotes(itens: list, tamanho: int):
    for inicio in range(0, len(itens), tamanho):
        yield itens[inicio : inicio + tamanho]


def _baixar_lote(lote: list[tuple[dict, int | None]], workers: int):
    def baixar(item: dict):
        url = montar_url_ons(item.get("FileRef"))
        if not url:
            raise RuntimeError("FileRef ausente no catálogo do ONS")
        return baixar_pdf_ons(url)

    resultados: list[tuple[dict, int | None, bytes | None, str | None]] = []
    if workers <= 1 or len(lote) == 1:
        for item, existente_id in lote:
            try:
                resultados.append((item, existente_id, baixar(item), None))
            except Exception as exc:
                resultados.append((item, existente_id, None, str(exc)))
        return resultados

    with ThreadPoolExecutor(max_workers=min(workers, len(lote))) as executor:
        futuros = [executor.submit(baixar, item) for item, _ in lote]
        for (item, existente_id), futuro in zip(lote, futuros):
            try:
                resultados.append((item, existente_id, futuro.result(), None))
            except Exception as exc:
                resultados.append((item, existente_id, None, str(exc)))
    return resultados


def importar(
    escopo: str = "relacionados",
    atualizar: bool = False,
    dry_run: bool = False,
    codigos: list[str] | None = None,
    limite: int | None = None,
    workers: int = 4,
) -> dict:
    import scripts._bootstrap  # noqa: F401  (carrega todos os modelos ORM)
    from consulta_operacional import migracoes, service
    from consulta_operacional.models import ConsultaDocumento
    from database import SessionLocal

    print(f"Consultando catálogo MPO do ONS ({ONS_API_MPO})...")
    itens = buscar_catalogo_ons()
    print(f"Catálogo normativo vigente: {len(itens)} documento(s) PDF.")

    if codigos:
        alvo = {
            normalizar_codigo(codigo).upper() for codigo in codigos if codigo.strip()
        }
        selecionados = [
            item
            for item in selecionar_itens(itens, "todos")
            if codigo_do_item(item).upper() in alvo
        ]
        encontrados = {codigo_do_item(item).upper() for item in selecionados}
        for faltante in sorted(alvo - encontrados):
            print(f"[aviso] código não encontrado no catálogo vigente: {faltante}")
    else:
        selecionados = selecionar_itens(itens, escopo)

    if limite is not None and limite > 0:
        selecionados = selecionados[:limite]
    print(f"Documentos selecionados: {len(selecionados)} (escopo={escopo}).")
    if not selecionados:
        return {"criados": 0, "atualizados": 0, "ignorados": 0, "falhas": 0}

    db = SessionLocal()
    try:
        migracoes.aplicar_migracoes(db)
        existentes = dict(
            db.query(ConsultaDocumento.codigo, ConsultaDocumento.id_documento).all()
        )
        admin = None if dry_run else _obter_admin(db)

        criados = atualizados = ignorados = 0
        pendentes: list[tuple[dict, int | None]] = []
        for item in selecionados:
            meta_base = montar_metadados(item)
            existente_id = existentes.get(meta_base["codigo"])
            if existente_id and not atualizar:
                print(f"[ok] já cadastrado: {meta_base['codigo']}")
                ignorados += 1
                continue
            if dry_run:
                acao = "atualizaria" if existente_id else "criaria"
                print(
                    f"[dry-run] {acao} {meta_base['codigo']} — {meta_base['titulo']} "
                    f"(rev {meta_base['revisao'] or '?'}, {meta_base['categoria']}, "
                    f"tema={meta_base['tema'] or '-'})"
                )
                continue
            pendentes.append((item, existente_id))

        if dry_run:
            print(
                f"Resumo (dry-run): seriam criados/atualizados={len(selecionados) - ignorados}, "
                f"ignorados={ignorados}"
            )
            return {"criados": 0, "atualizados": 0, "ignorados": ignorados, "falhas": 0}

        falhas = 0
        tamanho_lote = max(1, int(workers or 1))
        for lote in _lotes(pendentes, tamanho_lote):
            for item, existente_id, conteudo, erro in _baixar_lote(lote, workers):
                codigo = codigo_do_item(item)
                if erro or conteudo is None:
                    print(f"[falha] {codigo}: {erro}")
                    falhas += 1
                    continue
                try:
                    texto = _extrair_texto_pdf(conteudo)
                except Exception as exc:
                    print(
                        f"[aviso] {codigo}: falha ao extrair texto do PDF ({exc}); "
                        "documento será importado sem texto para RAG"
                    )
                    texto = ""
                if len(texto.strip()) < 50:
                    print(
                        f"[aviso] {codigo}: texto extraído muito curto ou vazio "
                        f"({len(texto.strip())} caracteres)"
                    )
                motivo = extrair_motivo_revisao(texto)
                meta = montar_metadados(item, motivo=motivo)
                dados = {
                    chave: valor
                    for chave, valor in meta.items()
                    if chave not in ("instalacoes", "arquivo_nome_original")
                }
                dados["conteudo_rag"] = texto
                dados["instalacoes_ids"] = _resolver_instalacoes(
                    db, meta["instalacoes"]
                )
                arquivo = (conteudo, meta["arquivo_nome_original"], "application/pdf")
                try:
                    if existente_id:
                        service.atualizar_documento(
                            db, admin, existente_id, dados, arquivo=arquivo
                        )
                        print(
                            f"[atualizado] {meta['codigo']} (revisão {meta['revisao']}, "
                            f"{len(texto)} caracteres)"
                        )
                        atualizados += 1
                    else:
                        doc = service.criar_documento(
                            db, admin, dados, arquivo=arquivo
                        )
                        print(
                            f"[criado] {meta['codigo']} (id {doc.id_documento}, "
                            f"revisão {meta['revisao']}, {len(texto)} caracteres, "
                            f"{len(dados['instalacoes_ids'])} instalações)"
                        )
                        criados += 1
                except Exception as exc:
                    try:
                        db.rollback()
                    except Exception:
                        pass
                    print(f"[falha] {codigo}: {type(exc).__name__}: {exc}")
                    falhas += 1

        print(
            f"Resumo: criados={criados}, atualizados={atualizados}, "
            f"ignorados={ignorados}, falhas={falhas}"
        )
        return {
            "criados": criados,
            "atualizados": atualizados,
            "ignorados": ignorados,
            "falhas": falhas,
        }
    finally:
        db.close()


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--escopo",
        choices=("relacionados", "todos"),
        default="relacionados",
        help="relacionados (padrão) ou todos os documentos normativos do MPO.",
    )
    parser.add_argument(
        "--atualizar",
        action="store_true",
        help="Atualiza documentos já cadastrados (gera revisão no histórico).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Lista o que seria feito sem baixar PDFs nem gravar no banco.",
    )
    parser.add_argument(
        "--codigos",
        default="",
        help="Lista de códigos separados por vírgula (busca em todo o catálogo).",
    )
    parser.add_argument(
        "--limite",
        type=int,
        default=None,
        help="Processa no máximo N documentos (útil para testes).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Downloads paralelos por lote (padrão 4).",
    )
    args = parser.parse_args()
    codigos = [c.strip() for c in args.codigos.split(",") if c.strip()]
    resultado = importar(
        escopo=args.escopo,
        atualizar=args.atualizar,
        dry_run=args.dry_run,
        codigos=codigos or None,
        limite=args.limite,
        workers=args.workers,
    )
    if resultado.get("falhas"):
        sys.exit(1)


if __name__ == "__main__":
    main()
