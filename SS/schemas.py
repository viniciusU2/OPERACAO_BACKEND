from pydantic import BaseModel, ConfigDict, Field
from datetime import datetime
from typing import Optional, Literal
from problemas_tipicos.schemas import SSProblemaIn, SSProblemaResponse


# BASE
class SolicitacaoServicoBase(BaseModel):

    numero_ss: Optional[str] = None
    numero_os: Optional[str] = None

    data_hora_solicitacao: Optional[datetime] = None
    data_hora_abertura: Optional[datetime] = None
    data_hora_limite: Optional[datetime] = None

    solicitante: Optional[str] = None
    matricula: Optional[str] = None
    funcao: Optional[str] = None

    telefone: Optional[str] = None
    email: Optional[str] = None
    orgao: Optional[str] = None

    instalacao: Optional[str] = None
    localizacao: Optional[str] = None
    complemento: Optional[str] = None

    id_ativo: Optional[int] = None
    id_grupo_ativo: Optional[int] = None
    id_funcao_operacao: Optional[int] = None
    escopo_ativo: Optional[Literal["GRUPO", "FASE"]] = None

    esquema_servico: Optional[str] = None
    centro_custo: Optional[str] = None

    causa: Optional[str] = None
    causa_secundaria: Optional[str] = None

    equipe: Optional[str] = None

    descricao_problema: Optional[str] = None

    prioridade: Optional[str] = None

    status: Optional[str] = "ABERTA"
    emissor: Optional[str] = None
    editado_por: Optional[str] = None


# CREATE
    problemas: list[SSProblemaIn] = []
    fotos: list[str] = Field(default_factory=list, max_length=5)

class SolicitacaoServicoCreate(SolicitacaoServicoBase):
    id_subestacao: Optional[int] = None


# UPDATE (todos opcionais)
class SolicitacaoServicoUpdate(BaseModel):

    id_subestacao: Optional[int] = None

    numero_ss: Optional[str] = None
    numero_os: Optional[str] = None

    data_hora_solicitacao: Optional[datetime] = None
    data_hora_abertura: Optional[datetime] = None
    data_hora_limite: Optional[datetime] = None

    solicitante: Optional[str] = None
    matricula: Optional[str] = None
    funcao: Optional[str] = None

    telefone: Optional[str] = None
    email: Optional[str] = None
    orgao: Optional[str] = None

    instalacao: Optional[str] = None
    localizacao: Optional[str] = None
    complemento: Optional[str] = None

    id_ativo: Optional[int] = None
    id_grupo_ativo: Optional[int] = None
    id_funcao_operacao: Optional[int] = None
    escopo_ativo: Optional[Literal["GRUPO", "FASE"]] = None

    esquema_servico: Optional[str] = None
    centro_custo: Optional[str] = None

    causa: Optional[str] = None
    causa_secundaria: Optional[str] = None

    equipe: Optional[str] = None

    descricao_problema: Optional[str] = None

    prioridade: Optional[str] = None

    status: Optional[str] = None
    emissor: Optional[str] = None
    editado_por: Optional[str] = None


    problemas: Optional[list[SSProblemaIn]] = None
    fotos: Optional[list[str]] = Field(default=None, max_length=5)

# RESPONSE
class SolicitacaoServicoResponse(SolicitacaoServicoBase):

    id: int
    id_ss: int
    id_subestacao: Optional[int] = None
    codigo_ativo: Optional[str] = None
    problemas: list[SSProblemaResponse] = []

    model_config = ConfigDict(from_attributes=True)


class SolicitacaoServicoPaginadaResponse(BaseModel):
    items: list[SolicitacaoServicoResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class FotoSSUploadOut(BaseModel):
    url: str
    nome_arquivo: str


class SolicitanteSSOut(BaseModel):
    nome: str
    matricula: str = ""
    funcao: str = ""
    telefone: str = ""
    email: str = ""


class SolicitacaoServicoCopiarLote(BaseModel):
    """Copia em lote de SS selecionadas."""

    ids_ss: list[int] = Field(min_length=1, max_length=500)


class SolicitacaoServicoCopiarLoteItem(BaseModel):
    id_ss: int
    numero_ss: str
    erro: Optional[str] = None


class SolicitacaoServicoCopiarLoteResponse(BaseModel):
    mensagem: str
    total_solicitado: int
    total_criadas: int
    total_com_erro: int
    criadas: list[SolicitacaoServicoCopiarLoteItem]
    erros: list[SolicitacaoServicoCopiarLoteItem]
