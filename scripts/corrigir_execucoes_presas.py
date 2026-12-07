"""Corrige execucoes de plano "presas" em OS encerrada/concluida.

Para cada execucao (plano_execucao) ainda vinculada (id_os) a uma OS de plano
finalizada, desvincula e recalcula ultima_execucao/proxima_execucao a partir de
data_fim_execucao (ou data_inicio_execucao), replicando o comportamento de
avancar_execucoes_plano_por_os.

Uso (na raiz do backend, com o venv ativo):
    python scripts/corrigir_execucoes_presas.py

Le as credenciais do banco do DATABASE_URL do .env (mesma config do backend),
entao funciona local e na VPS sem alterar nada.
"""

import sys
from datetime import date, datetime
from pathlib import Path

from dateutil.relativedelta import relativedelta
from sqlalchemy import text

# Garante que "database" (que carrega o .env) seja importavel a partir da raiz.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from database import engine  # noqa: E402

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


def horario_inicio_plano(data: date | datetime) -> datetime:
    return datetime(data.year, data.month, data.day, 8, 0)


def proxima_execucao(data_base, periodicidade, intervalo) -> datetime:
    delta = DELTA.get(periodicidade, lambda i: relativedelta(months=2 * i))
    return horario_inicio_plano(data_base) + delta(intervalo or 1)


def main():
    with engine.connect() as conn:
        linhas = conn.execute(
            text(
                """
                SELECT pe.id_execucao, pi.periodicidade, pi.intervalo,
                       os.data_inicio_execucao, os.data_fim_execucao
                FROM plano_execucao pe
                JOIN ordem_servico os ON os.id_os = pe.id_os
                JOIN plano_item pi ON pi.id_plano_item = pe.id_plano_item
                WHERE os.origem = 'PLANO_MANUTENCAO'
                  AND UPPER(os.status) IN ('ENCERRADA', 'CONCLUIDA')
                ORDER BY pe.id_execucao
                """
            )
        ).fetchall()

        print(f"execucoes presas encontradas: {len(linhas)}")

        corrigidas = 0
        puladas = 0
        for id_execucao, periodicidade, intervalo, inicio, fim in linhas:
            data_base = fim or inicio
            if not data_base:
                puladas += 1
                continue

            proxima = proxima_execucao(data_base, periodicidade, intervalo)
            conn.execute(
                text(
                    """
                    UPDATE plano_execucao
                    SET id_os = NULL, ultima_execucao = :u, proxima_execucao = :p
                    WHERE id_execucao = :i
                    """
                ),
                {"u": data_base, "p": proxima, "i": id_execucao},
            )
            corrigidas += 1

        conn.commit()
        print(f"execucoes corrigidas: {corrigidas} | puladas (sem data): {puladas}")

        restantes = conn.execute(
            text(
                """
                SELECT COUNT(*)
                FROM plano_execucao pe
                JOIN ordem_servico os ON os.id_os = pe.id_os
                WHERE UPPER(os.status) IN ('ENCERRADA', 'CONCLUIDA')
                """
            )
        ).scalar()
        print(f"execucoes ainda vinculadas a OS encerrada: {restantes}")


if __name__ == "__main__":
    main()
