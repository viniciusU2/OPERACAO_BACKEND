"""Cadastra ativos em lote a partir de uma planilha Excel.

Diferente do endpoint ``POST /ativos/importar-xlsx`` (que exige IDs), este
script aceita os nomes usados nas planilhas de campo:

* **Subestação / Instalação** -> ``subestacao.nome`` (ex.: ``LT BJD-JAB C1``)
* **Tipo de ativo** -> ``tipo_ativo.nome`` (ex.: ``Torre``)
* **Código Função de Transmissão** -> ``funcao_operacao.codigo`` da instalação

Se a função de transmissão não existir na instalação, ela é criada com a
descrição da planilha (use ``--nao-criar-funcao`` para desligar).

O cadastro é idempotente por ``(id_subestacao, codigo_ativo)``: ativos que já
existem são atualizados com os valores da planilha. Ao final, os grupos de
ativo são sincronizados para que os ativos apareçam no seletor de OS/SS/SI.

Uso:

    python scripts/cadastrar_ativos_xlsx.py planilha.xlsx --dry-run
    python scripts/cadastrar_ativos_xlsx.py planilha.xlsx
    python scripts/cadastrar_ativos_xlsx.py planilha.xlsx --aba Ativos --somente-novos
    python scripts/cadastrar_ativos_xlsx.py planilha.xlsx \
        --substituir "BJD-JAB C3=BJD-JAB C1" \
        --substituir "GOR-BJD C3=BJD-JAB C1"

``--substituir ANTIGO=NOVO`` aplica troca literal no codigo do ativo e na
descricao da funcao de transmissao (util para reaproveitar a planilha de outra
linha).
"""

from __future__ import annotations

import argparse
import numbers
import sys
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import RAIZ  # noqa: E402,F401

import pandas as pd  # noqa: E402
from sqlalchemy import func  # noqa: E402

from ATIVO.grupos_ativos import sincronizar_grupos_ativos  # noqa: E402
from database import SessionLocal  # noqa: E402
from funcao_operacao.service import normalizar_codigo  # noqa: E402
from models.Ativo import Ativo  # noqa: E402
from models.familias_models import TipoAtivo  # noqa: E402
from models.fo import FuncaoOperacao  # noqa: E402
from models.instalacao_models import Subestacao  # noqa: E402

EXCEL_EPOCH = date(1899, 12, 30)

# Limites das colunas em models/Ativo.py
LIMITES = {
    "codigo_ativo": 50,
    "fabricante": 100,
    "modelo": 100,
    "especie": 100,
    "numero_serie": 100,
    "status": 30,
    "bay": 50,
    "fase": 50,
    "codigo_linha": 100,
    "estrutura_operacional": 50,
    "sentido": 50,
    "tipo_estrutura": 100,
}

ALIASES = {
    "id_subestacao": "id_subestacao",
    "subestacao": "subestacao",
    "instalacao": "subestacao",
    "nome_instalacao": "subestacao",
    "id_tipo_ativo": "id_tipo_ativo",
    "tipo_de_ativo": "tipo_de_ativo",
    "tipo_ativo": "tipo_de_ativo",
    "tipo": "tipo_de_ativo",
    "id_funcao_operacao": "id_funcao_operacao",
    "codigo_funcao_de_transmissao": "codigo_funcao",
    "codigo_funcao_transmissao": "codigo_funcao",
    "codigo_funcao_operacao": "codigo_funcao",
    "codigo_ft": "codigo_funcao",
    "funcao_de_transmissao": "codigo_funcao",
    "descricao_funcao_de_transmissao": "descricao_funcao",
    "descricao_da_funcao_de_transmissao": "descricao_funcao",
    "descricao_ft": "descricao_funcao",
    "codigo_ativo": "codigo_ativo",
    "codigo": "codigo_ativo",
    "fabricante": "fabricante",
    "modelo": "modelo",
    "especie": "especie",
    "numero_serie": "numero_serie",
    "tensao_nominal_kv": "tensao_nominal_kv",
    "data_instalacao": "data_instalacao",
    "status": "status",
    "bay": "bay",
    "fase": "fase",
    "vao_vante_m": "vao_vante_m",
    "sentido": "sentido",
    "tipo_estrutura": "tipo_estrutura",
    "codigo_linha": "codigo_linha",
    "estrutura_operacional": "estrutura_operacional",
}

STATUS = {
    "EM_OPERACAO": "EM_OPERACAO",
    "EM OPERACAO": "EM_OPERACAO",
    "OPERACAO": "EM_OPERACAO",
    "OPERANTE": "EM_OPERACAO",
    "ATIVO": "EM_OPERACAO",
    "SOBRESSALENTE": "SOBRESSALENTE",
    "RESERVA": "SOBRESSALENTE",
    "SUCATA": "SUCATA",
    "DESATIVADO": "DESATIVADO",
    "INATIVO": "DESATIVADO",
}


class PlanilhaInvalida(Exception):
    pass


def sem_acento(valor: object) -> str:
    texto = unicodedata.normalize("NFKD", str(valor or ""))
    return "".join(c for c in texto if not unicodedata.combining(c))


def chave(valor: object) -> str:
    return "_".join(sem_acento(valor).strip().lower().replace("-", " ").split())


def nome_normalizado(valor: object) -> str:
    return " ".join(sem_acento(valor).strip().upper().split())


def texto(valor: object) -> str | None:
    if valor is None:
        return None
    try:
        if pd.isna(valor):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(valor, str):
        valor = valor.strip()
        if not valor or valor == "-":
            return None
    return str(valor)


def decimal(valor: object) -> Decimal | None:
    valor = texto(valor)
    if valor is None:
        return None
    try:
        return Decimal(str(valor).replace(",", "."))
    except Exception:
        raise PlanilhaInvalida(f"valor numerico invalido: {valor!r}")


def data(valor: object) -> date | None:
    if valor is None:
        return None
    try:
        if pd.isna(valor):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if isinstance(valor, numbers.Real) and not isinstance(valor, bool):
        return EXCEL_EPOCH + timedelta(days=int(valor))
    bruto = texto(valor)
    if bruto is None:
        return None
    for formato in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(bruto, formato).date()
        except ValueError:
            continue
    raise PlanilhaInvalida(f"data invalida: {bruto!r}")


def status(valor: object) -> str:
    bruto = texto(valor)
    if bruto is None:
        return "EM_OPERACAO"
    chave_status = nome_normalizado(bruto)
    return STATUS.get(chave_status, bruto)


def prefixar_erro(linha: int, mensagem: str) -> PlanilhaInvalida:
    return PlanilhaInvalida(f"Linha {linha}: {mensagem}")


def mapear_colunas(df: pd.DataFrame) -> pd.DataFrame:
    renomeadas = {}
    for coluna in df.columns:
        canonica = ALIASES.get(chave(coluna))
        if canonica:
            renomeadas[coluna] = canonica
    df = df.rename(columns=renomeadas)

    duplicadas = [c for c in df.columns if list(df.columns).count(c) > 1]
    if duplicadas:
        raise PlanilhaInvalida(
            f"Colunas duplicadas na planilha: {', '.join(sorted(set(duplicadas)))}"
        )
    return df


def ler_planilha(caminho: Path, aba: str | None) -> list[dict]:
    try:
        df = pd.read_excel(caminho, sheet_name=aba if aba else 0)
    except Exception as exc:
        raise PlanilhaInvalida(f"Nao foi possivel ler {caminho}: {exc}")

    if isinstance(df, dict):
        raise PlanilhaInvalida(
            "A planilha tem varias abas. Informe qual usar com --aba. "
            f"Disponiveis: {', '.join(df.keys())}"
        )

    df = mapear_colunas(df)
    colunas = set(df.columns)

    tem_instalacao = "subestacao" in colunas or "id_subestacao" in colunas
    tem_tipo = "tipo_de_ativo" in colunas or "id_tipo_ativo" in colunas
    if "codigo_ativo" not in colunas:
        raise PlanilhaInvalida("Coluna obrigatoria ausente: Codigo Ativo")
    if not tem_instalacao:
        raise PlanilhaInvalida(
            "Coluna obrigatoria ausente: Subestacao/Instalacao (ou id_subestacao)"
        )
    if not tem_tipo:
        raise PlanilhaInvalida(
            "Coluna obrigatoria ausente: Tipo de ativo (ou id_tipo_ativo)"
        )

    registros = []
    for indice, row in df.iterrows():
        linha = int(indice) + 2
        codigo_ativo = texto(row.get("codigo_ativo"))
        if codigo_ativo is None:
            continue

        registro = {
            "linha": linha,
            "codigo_ativo": codigo_ativo,
            "id_subestacao": row.get("id_subestacao"),
            "subestacao": texto(row.get("subestacao")),
            "id_tipo_ativo": row.get("id_tipo_ativo"),
            "tipo_de_ativo": texto(row.get("tipo_de_ativo")),
            "id_funcao_operacao": row.get("id_funcao_operacao"),
            "codigo_funcao": texto(row.get("codigo_funcao")),
            "descricao_funcao": texto(row.get("descricao_funcao")),
        }
        for campo in (
            "fabricante", "modelo", "especie", "numero_serie", "status",
            "bay", "fase", "codigo_linha", "estrutura_operacional", "sentido",
            "tipo_estrutura",
        ):
            registro[campo] = texto(row.get(campo))
        registro["status"] = status(row.get("status"))
        registro["tensao_nominal_kv"] = decimal(row.get("tensao_nominal_kv"))
        registro["vao_vante_m"] = decimal(row.get("vao_vante_m"))
        registro["data_instalacao"] = data(row.get("data_instalacao"))

        for campo, limite in LIMITES.items():
            valor = registro.get(campo)
            if valor and len(str(valor)) > limite:
                raise prefixar_erro(
                    linha, f"{campo} tem {len(str(valor))} caracteres (maximo {limite})"
                )

        registros.append(registro)

    if not registros:
        raise PlanilhaInvalida("Nenhum ativo valido encontrado na planilha.")
    return registros


def _inteiro(valor: object) -> int | None:
    bruto = texto(valor)
    if bruto is None:
        return None
    try:
        return int(float(bruto))
    except (TypeError, ValueError):
        return None


def resolver_referencias(db, registros: list[dict]) -> tuple[dict, dict]:
    instalacoes = {
        nome_normalizado(nome): id_sub
        for id_sub, nome in db.query(Subestacao.id_subestacao, Subestacao.nome).all()
    }
    tipos = {
        nome_normalizado(nome): id_tipo
        for id_tipo, nome in db.query(TipoAtivo.id_tipo_ativo, TipoAtivo.nome).all()
    }

    for reg in registros:
        linha = reg["linha"]
        id_sub = _inteiro(reg["id_subestacao"])
        if id_sub is None:
            if not reg["subestacao"]:
                raise prefixar_erro(linha, "informe a subestacao/instalacao")
            id_sub = instalacoes.get(nome_normalizado(reg["subestacao"]))
            if id_sub is None:
                raise prefixar_erro(
                    linha,
                    f"instalacao {reg['subestacao']!r} nao encontrada. "
                    "Cadastre a instalacao antes de importar os ativos.",
                )
        reg["id_subestacao"] = id_sub

        id_tipo = _inteiro(reg["id_tipo_ativo"])
        if id_tipo is None:
            if not reg["tipo_de_ativo"]:
                raise prefixar_erro(linha, "informe o tipo de ativo")
            id_tipo = tipos.get(nome_normalizado(reg["tipo_de_ativo"]))
            if id_tipo is None:
                raise prefixar_erro(
                    linha, f"tipo de ativo {reg['tipo_de_ativo']!r} nao encontrado"
                )
        reg["id_tipo_ativo"] = id_tipo

    return instalacoes, tipos


def resolver_funcoes(db, registros: list[dict], criar: bool) -> list[str]:
    avisos: list[str] = []
    cache: dict[tuple[int, str], FuncaoOperacao] = {}

    existentes = db.query(FuncaoOperacao).all()
    for fo in existentes:
        cache[(fo.id_subestacao, normalizar_codigo(fo.codigo))] = fo

    for reg in registros:
        linha = reg["linha"]
        id_fo = _inteiro(reg["id_funcao_operacao"])
        codigo_fo = reg["codigo_funcao"]

        if id_fo is not None:
            fo = next(
                (item for item in existentes if item.id_funcao_operacao == id_fo), None
            )
            if fo is None:
                raise prefixar_erro(linha, f"funcao de transmissao {id_fo} nao existe")
            if fo.id_subestacao != reg["id_subestacao"]:
                raise prefixar_erro(
                    linha,
                    f"a funcao de transmissao {fo.codigo} pertence a outra instalacao",
                )
            reg["id_funcao_operacao"] = fo.id_funcao_operacao
            continue

        if not codigo_fo:
            reg["id_funcao_operacao"] = None
            continue

        codigo_fo = normalizar_codigo(codigo_fo)
        chave_fo = (reg["id_subestacao"], codigo_fo)
        fo = cache.get(chave_fo)

        if fo is None:
            if not criar:
                raise prefixar_erro(
                    linha,
                    f"funcao de transmissao {codigo_fo} nao existe na instalacao "
                    "(rode sem --nao-criar-funcao para cria-la)",
                )
            fo = FuncaoOperacao(
                id_subestacao=reg["id_subestacao"],
                codigo=codigo_fo,
                descricao=reg["descricao_funcao"] or codigo_fo,
            )
            db.add(fo)
            db.flush()
            cache[chave_fo] = fo
            existentes.append(fo)
            avisos.append(
                f"criada funcao de transmissao {codigo_fo} "
                f"(id {fo.id_funcao_operacao}, instalacao {reg['id_subestacao']})"
            )

        reg["id_funcao_operacao"] = fo.id_funcao_operacao

    return avisos


CAMPOS_ATUALIZAVEIS = (
    "id_tipo_ativo", "id_funcao_operacao", "fabricante", "modelo", "especie",
    "numero_serie", "tensao_nominal_kv", "data_instalacao", "status", "bay",
    "fase", "codigo_linha", "estrutura_operacional", "vao_vante_m", "sentido",
    "tipo_estrutura",
)


def aplicar_substituicoes(registros: list[dict], pares: list[tuple[str, str]]) -> None:
    if not pares:
        return
    for reg in registros:
        for campo in ("codigo_ativo", "descricao_funcao"):
            valor = reg.get(campo)
            if not valor:
                continue
            for antigo, novo in pares:
                valor = valor.replace(antigo, novo)
            reg[campo] = valor


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("planilha", type=Path, help="Caminho do arquivo .xlsx")
    parser.add_argument("--aba", help="Nome da aba (obrigatorio se houver varias)")
    parser.add_argument("--dry-run", action="store_true", help="Valida e mostra o resumo sem gravar")
    parser.add_argument(
        "--somente-novos",
        action="store_true",
        help="Nao altera ativos que ja existem (padrao: atualizar)",
    )
    parser.add_argument(
        "--nao-criar-funcao",
        action="store_true",
        help="Falha se a funcao de transmissao nao existir (padrao: criar)",
    )
    parser.add_argument(
        "--substituir",
        action="append",
        default=[],
        metavar="ANTIGO=NOVO",
        help="Troca literal no codigo do ativo e na descricao da funcao (pode repetir)",
    )
    args = parser.parse_args()

    substituicoes: list[tuple[str, str]] = []
    for par in args.substituir:
        if "=" not in par:
            print(f"ERRO: --substituir espera ANTIGO=NOVO, recebido {par!r}")
            return 1
        antigo, novo = par.split("=", 1)
        if not antigo:
            print(f"ERRO: --substituir com trecho vazio em {par!r}")
            return 1
        substituicoes.append((antigo, novo))

    try:
        registros = ler_planilha(args.planilha, args.aba)
    except PlanilhaInvalida as exc:
        print(f"ERRO: {exc}")
        return 1

    aplicar_substituicoes(registros, substituicoes)

    por_chave: dict[tuple[object, str], dict] = {}
    for reg in registros:
        chave_reg = (
            reg["id_subestacao"] if reg["id_subestacao"] is not None else reg["subestacao"],
            reg["codigo_ativo"].upper(),
        )
        if chave_reg in por_chave:
            print(
                f"ERRO: codigo {reg['codigo_ativo']!r} repetido nas linhas "
                f"{por_chave[chave_reg]['linha']} e {reg['linha']}"
            )
            return 1
        por_chave[chave_reg] = reg

    db = SessionLocal()
    try:
        try:
            resolver_referencias(db, registros)
        except PlanilhaInvalida as exc:
            db.rollback()
            print(f"ERRO: {exc}")
            return 1

        # Confere duplicidade agora que as instalacoes viraram IDs.
        vistas: dict[tuple[int, str], dict] = {}
        for reg in registros:
            chave_reg = (int(reg["id_subestacao"]), reg["codigo_ativo"].upper())
            if chave_reg in vistas:
                db.rollback()
                print(
                    f"ERRO: codigo {reg['codigo_ativo']!r} repetido nas linhas "
                    f"{vistas[chave_reg]['linha']} e {reg['linha']}"
                )
                return 1
            vistas[chave_reg] = reg

        try:
            avisos = resolver_funcoes(db, registros, criar=not args.nao_criar_funcao)
        except PlanilhaInvalida as exc:
            db.rollback()
            print(f"ERRO: {exc}")
            return 1

        for aviso in avisos:
            print(f"AVISO: {aviso}")

        codigos_por_instalacao: dict[int, list[str]] = {}
        for reg in registros:
            codigos_por_instalacao.setdefault(reg["id_subestacao"], []).append(reg["codigo_ativo"])

        existentes: dict[tuple[int, str], Ativo] = {}
        for id_sub, codigos in codigos_por_instalacao.items():
            for ativo in (
                db.query(Ativo)
                .filter(
                    Ativo.id_subestacao == id_sub,
                    func.upper(Ativo.codigo_ativo).in_([c.upper() for c in codigos]),
                )
                .all()
            ):
                existentes[(ativo.id_subestacao, (ativo.codigo_ativo or "").upper())] = ativo

        novos = [
            reg for reg in registros
            if (reg["id_subestacao"], reg["codigo_ativo"].upper()) not in existentes
        ]
        atualizados = [] if args.somente_novos else [
            reg for reg in registros
            if (reg["id_subestacao"], reg["codigo_ativo"].upper()) in existentes
        ]

        print(
            f"Planilha: {args.planilha.name} | linhas validas: {len(registros)} | "
            f"novos: {len(novos)} | atualizar: {len(atualizados)}"
        )
        for reg in novos[:5]:
            print(f"  + {reg['codigo_ativo']} (linha {reg['linha']})")
        if len(novos) > 5:
            print(f"  ... e mais {len(novos) - 5} novos")

        if args.dry_run:
            db.rollback()
            print("[dry-run] Nada foi gravado.")
            return 0

        for reg in novos:
            ativo = Ativo(
                id_subestacao=reg["id_subestacao"],
                id_tipo_ativo=reg["id_tipo_ativo"],
                id_funcao_operacao=reg["id_funcao_operacao"],
                codigo_ativo=reg["codigo_ativo"],
                **{campo: reg[campo] for campo in CAMPOS_ATUALIZAVEIS if campo != "id_tipo_ativo" and campo != "id_funcao_operacao"},
            )
            db.add(ativo)

        for reg in atualizados:
            ativo = existentes[(reg["id_subestacao"], reg["codigo_ativo"].upper())]
            for campo in CAMPOS_ATUALIZAVEIS:
                setattr(ativo, campo, reg[campo])

        db.flush()
        sincronizar_grupos_ativos(db)
        db.commit()

        print(
            f"OK: {len(novos)} ativos cadastrados, {len(atualizados)} atualizados, "
            "grupos sincronizados."
        )
        return 0
    except Exception as exc:
        db.rollback()
        print(f"ERRO: {exc}")
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
