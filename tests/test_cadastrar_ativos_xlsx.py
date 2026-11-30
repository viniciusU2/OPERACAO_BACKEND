"""Testes das rotinas de leitura da planilha de cadastro de ativos."""

import sys
import unittest
from datetime import date, datetime
from pathlib import Path

import pandas as pd

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))

import cadastrar_ativos_xlsx as script  # noqa: E402


class LeituraPlanilhaTest(unittest.TestCase):
    def test_data_serial_excel(self):
        self.assertEqual(script.data(46332), date(2026, 11, 6))

    def test_data_texto_e_datetime(self):
        self.assertEqual(script.data("06/11/2026"), date(2026, 11, 6))
        self.assertEqual(script.data("2026-11-06"), date(2026, 11, 6))
        self.assertEqual(script.data(datetime(2026, 11, 6, 12, 0)), date(2026, 11, 6))
        self.assertIsNone(script.data(None))

    def test_data_invalida(self):
        with self.assertRaises(script.PlanilhaInvalida):
            script.data("31/02/2026")

    def test_status_normaliza(self):
        self.assertEqual(script.status(None), "EM_OPERACAO")
        self.assertEqual(script.status("Em Operação"), "EM_OPERACAO")
        self.assertEqual(script.status("OPERANTE"), "EM_OPERACAO")
        self.assertEqual(script.status("SOBRESSALENTE"), "SOBRESSALENTE")
        self.assertEqual(script.status("Inativo"), "DESATIVADO")

    def test_texto_ignora_vazios(self):
        self.assertIsNone(script.texto(None))
        self.assertIsNone(script.texto(float("nan")))
        self.assertIsNone(script.texto("  "))
        self.assertIsNone(script.texto("-"))
        self.assertEqual(script.texto(" Torre "), "Torre")

    def test_mapear_colunas_da_planilha_de_campo(self):
        df = pd.DataFrame(
            [
                {
                    "Subestação": "LT BJD-JAB C1",
                    "Tipo de ativo": "Torre",
                    "Código Função de Transmissão": "LT-05C1",
                    "Descrição Função de Transmissão": "LINHA DE TRANSMISSÃO BJD-JAB C1",
                    "Codigo Ativo": "BJD-JAB C1-T001",
                    "Fabricante": "BRAMETAL",
                    "Modelo": "R52TE",
                    "Especie": "LINHA DE TRANSMISSAO",
                    "Numero Serie": None,
                    "Tensao Nominal kV": 500,
                    "Data Instalacao": 46332,
                    "Status": "EM_OPERACAO",
                    "Bay": "T001",
                    "Fase": "BJD",
                }
            ]
        )

        mapeada = script.mapear_colunas(df)

        for coluna in (
            "subestacao",
            "tipo_de_ativo",
            "codigo_funcao",
            "descricao_funcao",
            "codigo_ativo",
            "tensao_nominal_kv",
            "data_instalacao",
            "bay",
            "fase",
        ):
            self.assertIn(coluna, mapeada.columns)

    def test_substituicoes_afetam_codigo_e_descricao(self):
        registros = [
            {
                "codigo_ativo": "BJD-JAB C3-T001",
                "descricao_funcao": "LINHA DE TRANSMISSÃO GOR-BJD C3",
                "fabricante": "BJD-JAB C3",
            }
        ]

        script.aplicar_substituicoes(
            registros,
            [("BJD-JAB C3", "BJD-JAB C1"), ("GOR-BJD C3", "BJD-JAB C1")],
        )

        self.assertEqual(registros[0]["codigo_ativo"], "BJD-JAB C1-T001")
        self.assertEqual(registros[0]["descricao_funcao"], "LINHA DE TRANSMISSÃO BJD-JAB C1")
        # Nao mexe em campos que nao sejam codigo/descricao da funcao
        self.assertEqual(registros[0]["fabricante"], "BJD-JAB C3")

    def test_substituicoes_vazias_nao_alteram(self):
        registros = [{"codigo_ativo": "X", "descricao_funcao": "Y"}]
        script.aplicar_substituicoes(registros, [])
        self.assertEqual(registros[0]["codigo_ativo"], "X")


if __name__ == "__main__":
    unittest.main()
