"""Levantamento e baixa (encerramento) de OS abertas de planos de manutencao
de meses anteriores.

As OS geradas pelo plano ficam em ABERTA ate alguem dar baixa. Quando ficam
muito tempo abertas, o calendario anual repete a mesma OS em todas as
recorrencias (a execucao continua vinculada). Encerrar avanca a execucao e
para a repeticao.

Uso (na raiz do backend, com o venv ativo):
    python scripts/baixar_os_abertas_anteriores.py            # lista (nao altera)
    python scripts/baixar_os_abertas_anteriores.py --aplicar  # encerra as OS listadas

Escopo: OS ABERTA vinculadas a plano (id_plano_manutencao IS NOT NULL) com
data_inicio_programado antes de CORTE (meses anteriores).
"""

import sys
from datetime import datetime
from pathlib import Path

from dateutil.relativedelta import relativedelta
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from database import engine  # noqa: E402

CORTE = "2026-12-01"  # encerra OS programadas antes de dezembro/2026
STATUS_ABERTOS = ("ABERTA",)

DELTA = {
    "SEMANAL": lambda i: relativedelta(weeks=i),
    "MENSAL": lambda i: relativedelta(months=i),
    "BIMESTRAL": lambda i: relativedelta(months=2 * i),
    "TRIMESTRAL": lambda i: relativedelta(months=3 * i),
    "SEMESTRAL": lambda i: relativedelta(months=6 * i),
    "ANUAL": lambda i: relativedelta(years=i),
    "3_ANOS": lambda i: relativedelta(years=3 * i),
    "5_ANOS": lambda i: relativedelta(years=5 * i),
    "6_ANOS": lambda i: relativedelta(years=6 * i),
}


def horario_inicio_plano(data):
    return datetime(data.year, data.month, data.day, 8, 0)


def proxima_execucao(data_base, periodicidade, intervalo):
    delta = DELTA.get(periodicidade, lambda i: relativedelta(months=2 * i))
    return horario_inicio_plano(data_base) + delta(intervalo or 1)


def _carregar(conn):
    return conn.execute(
        text(
            """
            SELECT os.id_os, os.numero_os, os.id_ativo, a.codigo_ativo,
                   ta.nome AS tipo_ativo, s.nome AS subestacao,
                   os.id_plano_manutencao, os.data_inicio_programado,
                   os.data_fim_programado, os.data_inicio_execucao,
                   os.data_fim_execucao
            FROM ordem_servico os
            JOIN ativo a ON a.id_ativo = os.id_ativo
            JOIN tipo_ativo ta ON ta.id_tipo_ativo = a.id_tipo_ativo
            JOIN subestacao s ON s.id_subestacao = os.id_subestacao
            WHERE os.id_plano_manutencao IS NOT NULL
              AND UPPER(COALESCE(os.status, '')) IN :status
              AND os.data_inicio_programado IS NOT NULL
              AND os.data_inicio_programado < :corte
            ORDER BY os.data_inicio_programado, os.numero_os
            """
        ),
        {"status": STATUS_ABERTOS, "corte": CORTE},
    ).fetchall()


def listar():
    with engine.connect() as conn:
        linhas = _carregar(conn)
    print(f"OS ABERTA de meses anteriores (antes de {CORTE}): {len(linhas)}")
    por_tipo = {}
    for r in linhas:
        por_tipo.setdefault(r.tipo_ativo, []).append(r)
    for tipo, itens in sorted(por_tipo.items()):
        print(f"\n[{tipo}] {len(itens)} OS")
        for r in itens:
            print(
                f"  {r.data_inicio_programado.date()} | {r.subestacao} | "
                f"{r.codigo_ativo} | {r.numero_os} | plano #{r.id_plano_manutencao}"
            )


def aplicar():
    with engine.begin() as conn:
        linhas = _carregar(conn)
        print(f"OS a encerrar: {len(linhas)}")

        for r in linhas:
            inicio = r.data_inicio_execucao or r.data_inicio_programado
            fim = (
                r.data_fim_execucao
                or r.data_fim_programado
                or r.data_inicio_programado
            )

            # 1) encerra a OS
            conn.execute(
                text(
                    """
                    UPDATE ordem_servico
                    SET status = 'ENCERRADA',
                        data_inicio_execucao = :inicio,
                        data_fim_execucao = :fim
                    WHERE id_os = :id_os
                    """
                ),
                {"inicio": inicio, "fim": fim, "id_os": r.id_os},
            )

            # 2) avanca as execucoes vinculadas (desvincula e agenda a proxima)
            execucoes = conn.execute(
                text(
                    """
                    SELECT pe.id_execucao, pi.periodicidade, pi.intervalo
                    FROM plano_execucao pe
                    JOIN plano_item pi ON pi.id_plano_item = pe.id_plano_item
                    WHERE pe.id_os = :id_os
                    """
                ),
                {"id_os": r.id_os},
            ).fetchall()

            for id_execucao, periodicidade, intervalo in execucoes:
                proxima = proxima_execucao(fim, periodicidade, intervalo)
                conn.execute(
                    text(
                        """
                        UPDATE plano_execucao
                        SET id_os = NULL, ultima_execucao = :fim,
                            proxima_execucao = :proxima
                        WHERE id_execucao = :id_execucao
                        """
                    ),
                    {"fim": fim, "proxima": proxima, "id_execucao": id_execucao},
                )

    print("Baixa concluida.")


if __name__ == "__main__":
    if "--aplicar" in sys.argv:
        aplicar()
    else:
        listar()
