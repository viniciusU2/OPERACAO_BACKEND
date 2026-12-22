"""Catálogo fixo da Central de Consulta Operacional."""

CATEGORIAS_DOCUMENTO = [
    {"key": "PROCEDIMENTO_REDE_ONS", "label": "Procedimentos de Rede – ONS"},
    {"key": "ROTINA_OPERACIONAL", "label": "Rotinas Operacionais – RO"},
    {"key": "INSTRUCAO_OPERACAO", "label": "Instruções de Operação – IO"},
    {"key": "PROCEDIMENTO_INTERNO", "label": "Procedimentos internos do agente"},
    {"key": "PROCEDIMENTO_EMERGENCIA", "label": "Procedimentos de emergência"},
    {"key": "GUIA_CONSULTA_RAPIDA", "label": "Guias de consulta rápida"},
]

CATEGORIAS_LABEL = {item["key"]: item["label"] for item in CATEGORIAS_DOCUMENTO}

TEMAS_OPERACIONAIS = [
    {
        "key": "recomposicao_linhas",
        "label": "Recomposição de linhas",
        "descricao": "Recomposição de linhas de transmissão após desligamento.",
    },
    {
        "key": "recomposicao_subestacoes",
        "label": "Recomposição de subestações",
        "descricao": "Recomposição e restabelecimento de instalações de subestação.",
    },
    {
        "key": "desligamento_linhas",
        "label": "Desligamento de linhas",
        "descricao": "Desligamentos programados ou intempestivos de linhas.",
    },
    {
        "key": "desligamento_total",
        "label": "Desligamento total",
        "descricao": "Desligamento total de subestação ou instalação.",
    },
    {
        "key": "energizacao_equipamentos",
        "label": "Energização de equipamentos",
        "descricao": "Energização de reatores, transformadores, linhas e demais equipamentos.",
    },
    {
        "key": "intervencoes",
        "label": "Intervenções",
        "descricao": "Intervenções programadas e condições operativas especiais.",
    },
    {
        "key": "perturbacoes",
        "label": "Perturbações",
        "descricao": "Perturbações no sistema elétrico e atuação de proteções.",
    },
    {
        "key": "comunicacao_operacional",
        "label": "Comunicação operacional",
        "descricao": "Rotinas de comunicação entre operadores, centros e agentes.",
    },
]

TEMAS_LABEL = {item["key"]: item["label"] for item in TEMAS_OPERACIONAIS}

SITUACOES_DOCUMENTO = [
    {"key": "VIGENTE", "label": "Vigente"},
    {"key": "EM_REVISAO", "label": "Em revisão"},
    {"key": "REVOGADO", "label": "Revogado"},
    {"key": "SUBSTITUIDO", "label": "Substituído"},
]

SITUACOES_LABEL = {item["key"]: item["label"] for item in SITUACOES_DOCUMENTO}

STATUS_DOCUMENTO = [
    {"key": "RASCUNHO", "label": "Rascunho"},
    {"key": "EM_APROVACAO", "label": "Em aprovação"},
    {"key": "PUBLICADO", "label": "Publicado"},
    {"key": "ARQUIVADO", "label": "Arquivado"},
]

STATUS_DOCUMENTO_LABEL = {item["key"]: item["label"] for item in STATUS_DOCUMENTO}

STATUS_GUIA = [
    {"key": "RASCUNHO", "label": "Rascunho"},
    {"key": "EM_APROVACAO", "label": "Em aprovação"},
    {"key": "APROVADO", "label": "Aprovado"},
    {"key": "ARQUIVADO", "label": "Arquivado"},
]

STATUS_GUIA_LABEL = {item["key"]: item["label"] for item in STATUS_GUIA}

ROLES_LEITURA = ("admin", "mantenedor", "operador")
ROLES_GESTAO = ("admin", "mantenedor")
ROLES_EXCLUSAO = ("admin",)


def validar_categoria(valor: str | None) -> str:
    chave = (valor or "").strip().upper()
    if chave not in CATEGORIAS_LABEL:
        raise ValueError("Categoria documental inválida")
    return chave


def validar_tema(valor: str | None) -> str | None:
    if valor is None:
        return None
    chave = valor.strip()
    if not chave:
        return None
    if chave not in TEMAS_LABEL:
        raise ValueError("Tema operacional inválido")
    return chave


def validar_situacao(valor: str | None) -> str:
    chave = (valor or "").strip().upper()
    if chave not in SITUACOES_LABEL:
        raise ValueError("Situação documental inválida")
    return chave


def validar_status_documento(valor: str | None) -> str:
    chave = (valor or "").strip().upper()
    if chave not in STATUS_DOCUMENTO_LABEL:
        raise ValueError("Status do documento inválido")
    return chave


def validar_status_guia(valor: str | None) -> str:
    chave = (valor or "").strip().upper()
    if chave not in STATUS_GUIA_LABEL:
        raise ValueError("Status do guia inválido")
    return chave
