"""Testes da edicao de OS em lote (funcoes puras, sem banco)."""

import unittest
from datetime import datetime
from types import SimpleNamespace

from OS import ordem_de_servico as os_service
from OS.schemas import OrdemServicoEdicaoLote

INICIO = datetime(2026, 12, 1, 8, 0)
FIM = datetime(2026, 12, 1, 17, 0)


def _os(**kwargs):
    base = dict(
        id_os=1,
        numero_os="OS-1",
        status="ABERTA",
        data_inicio_programado=None,
        data_fim_programado=None,
        data_inicio_execucao=None,
        data_fim_execucao=None,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


class CamposEdicaoLoteTests(unittest.TestCase):
    def test_envia_somente_campos_explicitos(self):
        payload = OrdemServicoEdicaoLote(ids_os=[1, 2], status="programada")

        self.assertEqual(
            os_service.campos_edicao_lote(payload), {"status": "programada"}
        )

    def test_null_explicito_limpa_a_data(self):
        payload = OrdemServicoEdicaoLote(
            ids_os=[1], data_fim_execucao=None
        )

        self.assertEqual(
            os_service.campos_edicao_lote(payload), {"data_fim_execucao": None}
        )

    def test_ids_nao_entram_nas_alteracoes(self):
        payload = OrdemServicoEdicaoLote(ids_os=[7], data_inicio_execucao=INICIO)

        self.assertNotIn("ids_os", os_service.campos_edicao_lote(payload))

    def test_envia_responsavel_explicito(self):
        payload = OrdemServicoEdicaoLote(ids_os=[1], responsavel="Vinicius")

        self.assertEqual(
            os_service.campos_edicao_lote(payload), {"responsavel": "Vinicius"}
        )


class ValidarEdicaoLoteTests(unittest.TestCase):
    def test_encerrar_com_datas_validas(self):
        ordem = _os()

        self.assertIsNone(
            os_service.validar_edicao_lote_os(
                ordem,
                {
                    "status": "encerrada",
                    "data_inicio_execucao": INICIO,
                    "data_fim_execucao": FIM,
                },
            )
        )

    def test_encerrar_usa_datas_ja_cadastradas(self):
        ordem = _os(
            data_inicio_execucao=INICIO,
            data_fim_execucao=FIM,
        )

        self.assertIsNone(
            os_service.validar_edicao_lote_os(ordem, {"status": "ENCERRADA"})
        )

    def test_encerrar_sem_fim_da_execucao_falha(self):
        ordem = _os(data_inicio_execucao=INICIO)

        erro = os_service.validar_edicao_lote_os(ordem, {"status": "ENCERRADA"})

        self.assertIn("fim da execucao", erro)

    def test_datas_invertidas_falham(self):
        ordem = _os()

        erro = os_service.validar_edicao_lote_os(
            ordem,
            {
                "data_inicio_execucao": FIM,
                "data_fim_execucao": INICIO,
            },
        )

        self.assertIn("anterior", erro)

    def test_programada_exige_periodo_programado(self):
        ordem = _os()

        erro = os_service.validar_edicao_lote_os(ordem, {"status": "PROGRAMADA"})

        self.assertIn("PROGRAMADA", erro)

    def test_programada_aceita_datas_informadas(self):
        ordem = _os()

        self.assertIsNone(
            os_service.validar_edicao_lote_os(
                ordem,
                {
                    "status": "PROGRAMADA",
                    "data_inicio_programado": INICIO,
                    "data_fim_programado": FIM,
                },
            )
        )

    def test_status_invalido_falha(self):
        ordem = _os()

        erro = os_service.validar_edicao_lote_os(ordem, {"status": "INVENTADO"})

        self.assertIn("status invalido", erro)

    def test_status_vazio_falha(self):
        ordem = _os()

        erro = os_service.validar_edicao_lote_os(ordem, {"status": "  "})

        self.assertIn("vazio", erro)


class AplicarEdicaoLoteTests(unittest.TestCase):
    def test_normaliza_status_e_aplica_datas(self):
        ordem = _os()

        os_service.aplicar_edicao_lote_os(
            ordem,
            {
                "status": "em_execucao",
                "data_inicio_execucao": INICIO,
                "data_fim_execucao": FIM,
            },
        )

        self.assertEqual(ordem.status, "EM_EXECUCAO")
        self.assertEqual(ordem.data_inicio_execucao, INICIO)
        self.assertEqual(ordem.data_fim_execucao, FIM)

    def test_nao_altera_campos_ausentes(self):
        ordem = _os(status="ABERTA", data_inicio_programado=INICIO)

        os_service.aplicar_edicao_lote_os(ordem, {"status": "PROGRAMADA"})

        self.assertEqual(ordem.status, "PROGRAMADA")
        self.assertEqual(ordem.data_inicio_programado, INICIO)

    def test_aplica_responsavel(self):
        ordem = _os()

        os_service.aplicar_edicao_lote_os(
            ordem,
            {
                "responsavel": "  Vinicius  ",
                "responsavel_manutencao": "Edinei",
                "responsavel_operacao": "",
            },
        )

        self.assertEqual(ordem.responsavel, "Vinicius")
        self.assertEqual(ordem.responsavel_manutencao, "Edinei")
        self.assertIsNone(ordem.responsavel_operacao)


if __name__ == "__main__":
    unittest.main()
