"""Testes unitários (sem banco) da Central de Consulta Operacional."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from consulta_operacional import catalogo, service


class NormalizacaoTests(unittest.TestCase):
    def test_normalizar_texto_remove_acentos_e_espacos(self):
        self.assertEqual(
            service.normalizar_texto("  Recomposição   BJD–Jaíba  "),
            "recomposicao bjd–jaiba",
        )

    def test_normalizar_texto_vazio(self):
        self.assertEqual(service.normalizar_texto(None), "")


class ParseIdsTests(unittest.TestCase):
    def test_lista_json(self):
        self.assertEqual(service.parse_ids("[1, 2, 2, 3]"), [1, 2, 3])

    def test_lista_csv(self):
        self.assertEqual(service.parse_ids("1, 2;3"), [1, 2, 3])

    def test_valores_vazios(self):
        self.assertEqual(service.parse_ids(None), [])
        self.assertEqual(service.parse_ids("  "), [])
        self.assertEqual(service.parse_ids("[]"), [])

    def test_invalido_dispara_400(self):
        with self.assertRaises(HTTPException) as ctx:
            service.parse_ids("abc")
        self.assertEqual(ctx.exception.status_code, 400)

    def test_json_invalido_dispara_400(self):
        with self.assertRaises(HTTPException) as ctx:
            service.parse_ids("[1, x]")
        self.assertEqual(ctx.exception.status_code, 400)


class ParsePalavrasChaveTests(unittest.TestCase):
    def test_separadores_e_deduplicacao(self):
        resultado = service.parse_palavras_chave(
            "Recomposição, BJD; bjd\nJaíba"
        )
        self.assertEqual(resultado, ["Recomposição", "BJD", "Jaíba"])

    def test_lista(self):
        self.assertEqual(service.parse_palavras_chave(["  RO  ", "RO"]), ["RO"])

    def test_vazio(self):
        self.assertEqual(service.parse_palavras_chave(None), [])


class ParseDataTests(unittest.TestCase):
    def test_data_iso(self):
        self.assertEqual(str(service.parse_data("2026-11-24")), "2026-11-24")

    def test_data_iso_com_hora(self):
        self.assertEqual(str(service.parse_data("2026-11-24T10:00:00")), "2026-11-24")

    def test_vazio_retorna_none(self):
        self.assertIsNone(service.parse_data(""))
        self.assertIsNone(service.parse_data(None))

    def test_invalida_dispara_400(self):
        with self.assertRaises(HTTPException) as ctx:
            service.parse_data("24/11/2026", "vigência")
        self.assertEqual(ctx.exception.status_code, 400)


class GerarTrechosTests(unittest.TestCase):
    def test_texto_vazio(self):
        self.assertEqual(service.gerar_trechos(""), [])
        self.assertEqual(service.gerar_trechos(None), [])

    def test_texto_curto(self):
        self.assertEqual(service.gerar_trechos("Conteúdo do guia"), ["Conteúdo do guia"])

    def test_agrupa_paragrafos_respeitando_tamanho(self):
        texto = "Parágrafo um.\n\nParágrafo dois.\n\nParágrafo três."
        trechos = service.gerar_trechos(texto, tamanho=30, sobreposicao=5)
        self.assertGreater(len(trechos), 1)
        self.assertTrue(all(len(t) <= 30 for t in trechos))

    def test_paragrafo_longo_quebra_com_sobreposicao(self):
        texto = "A" * 250
        trechos = service.gerar_trechos(texto, tamanho=100, sobreposicao=10)
        self.assertEqual([len(t) for t in trechos], [100, 100, 70])

    def test_normaliza_crlf(self):
        self.assertEqual(service.gerar_trechos("linha1\r\nlinha2"), ["linha1\nlinha2"])


class CatalogoTests(unittest.TestCase):
    def test_categorias_oficiais(self):
        self.assertEqual(len(catalogo.CATEGORIAS_DOCUMENTO), 6)
        self.assertEqual(len(catalogo.TEMAS_OPERACIONAIS), 8)

    def test_validar_categoria(self):
        self.assertEqual(
            catalogo.validar_categoria("rotina_operacional"), "ROTINA_OPERACIONAL"
        )
        with self.assertRaises(ValueError):
            catalogo.validar_categoria("INVALIDA")

    def test_validar_tema(self):
        self.assertEqual(catalogo.validar_tema("intervencoes"), "intervencoes")
        self.assertIsNone(catalogo.validar_tema(""))
        with self.assertRaises(ValueError):
            catalogo.validar_tema("tema_inexistente")

    def test_validar_status_e_situacao(self):
        self.assertEqual(catalogo.validar_status_documento("publicado"), "PUBLICADO")
        self.assertEqual(catalogo.validar_status_guia("aprovado"), "APROVADO")
        self.assertEqual(catalogo.validar_situacao("vigente"), "VIGENTE")
        with self.assertRaises(ValueError):
            catalogo.validar_status_documento("XPTO")
        with self.assertRaises(ValueError):
            catalogo.validar_situacao("XPTO")


class TermosBuscaTests(unittest.TestCase):
    def test_codigo_com_ponto_final(self):
        self.assertEqual(service._termos_busca("RO-EP.BR.01."), ["ro-ep.br.01"])

    def test_codigo_ons_composto(self):
        self.assertEqual(
            service._termos_busca("IO-OI.NE.BJD"), ["io-oi.ne.bjd"]
        )

    def test_travessao_expande_subtokens(self):
        self.assertEqual(
            service._termos_busca("Recomposição BJD–JAÍBA"),
            ["recomposicao", "bjd", "jaiba"],
        )

    def test_consulta_vazia(self):
        self.assertEqual(service._termos_busca("   "), [])

    def test_ignora_palavras_de_ligacao(self):
        self.assertEqual(
            service._termos_busca("IO.PM da SE BJD"),
            ["io.pm", "se", "bjd"],
        )

    def test_consulta_so_com_palavras_de_ligacao(self):
        self.assertEqual(service._termos_busca("da de do"), ["da", "de", "do"])

    def test_codigo_unico_com_hifen_nao_e_expandido(self):
        self.assertEqual(
            service._termos_busca("TESTE-CONS-001"), ["teste-cons-001"]
        )

    def test_termos_repetidos_sao_únicos(self):
        self.assertEqual(service._termos_busca("BJD bjd"), ["bjd"])

    def test_variantes_ponto_para_hifen(self):
        self.assertEqual(service._variantes_busca("io.pm"), ["io.pm", "io-pm"])

    def test_variantes_sem_ponto_nao_muda(self):
        self.assertEqual(service._variantes_busca("bjd"), ["bjd"])
        self.assertEqual(service._variantes_busca("io-pm"), ["io-pm"])


class TemasPorTextoTests(unittest.TestCase):
    def test_encontra_tema_por_label(self):
        self.assertIn(
            "recomposicao_linhas",
            service._temas_por_texto("recomposicao"),
        )

    def test_termo_sem_tema(self):
        self.assertEqual(service._temas_por_texto("xyz"), [])


class ArquivoPdfTests(unittest.TestCase):
    def test_rejeita_extensao_invalida(self):
        with self.assertRaises(HTTPException) as ctx:
            service.salvar_arquivo_pdf(b"%PDF-1.4", "documento.docx")
        self.assertEqual(ctx.exception.status_code, 400)

    def test_rejeita_arquivo_vazio(self):
        with self.assertRaises(HTTPException) as ctx:
            service.salvar_arquivo_pdf(b"", "documento.pdf")
        self.assertEqual(ctx.exception.status_code, 400)

    def test_rejeita_arquivo_grande(self):
        with patch.object(service, "TAMANHO_MAXIMO_ARQUIVO", 5):
            with self.assertRaises(HTTPException) as ctx:
                service.salvar_arquivo_pdf(b"%PDF-1.4 grande", "doc.pdf")
        self.assertEqual(ctx.exception.status_code, 413)

    def test_salva_pdf_com_nome_uuid(self):
        with tempfile.TemporaryDirectory() as pasta:
            with patch.object(service, "PASTA_UPLOADS", Path(pasta)):
                nome, destino, tamanho = service.salvar_arquivo_pdf(
                    b"%PDF-1.4 teste", "C:\\tmp\\Manual Operacional.pdf"
                )
                self.assertEqual(nome, "Manual Operacional.pdf")
                self.assertEqual(tamanho, len(b"%PDF-1.4 teste"))
                self.assertTrue(destino.name.endswith(".pdf"))
                self.assertEqual(len(destino.stem), 32)
                self.assertEqual(destino.read_bytes(), b"%PDF-1.4 teste")


class BuscaPorCategoriaTests(unittest.TestCase):
    """A busca com categoria documental não deve devolver guias (exceto GUIA_CONSULTA_RAPIDA)."""

    def _buscar(self, categoria):
        from unittest.mock import MagicMock

        from consulta_operacional import service as svc

        db = MagicMock()
        with patch.object(svc, "_query_documentos") as q_docs, patch.object(
            svc, "_query_guias"
        ) as q_guias, patch.object(
            svc, "_serializar_documentos", return_value=[]
        ), patch.object(svc, "_serializar_guias", return_value=[]):
            q_docs.return_value.all.return_value = []
            q_guias.return_value.all.return_value = []
            resultado = svc.buscar(db, None, categoria=categoria)
        return resultado, q_guias.called

    def test_categoria_ons_nao_inclui_guias(self):
        resultado, chamou_guias = self._buscar("PROCEDIMENTO_REDE_ONS")
        self.assertFalse(chamou_guias)
        self.assertEqual(resultado.total_guias, 0)

    def test_categoria_guias_consulta_rapida_inclui_guias(self):
        resultado, chamou_guias = self._buscar("GUIA_CONSULTA_RAPIDA")
        self.assertTrue(chamou_guias)
        self.assertEqual(resultado.total_guias, 0)

    def test_sem_categoria_inclui_guias(self):
        resultado, chamou_guias = self._buscar(None)
        self.assertTrue(chamou_guias)
        self.assertEqual(resultado.total_guias, 0)


class SerializacaoTests(unittest.TestCase):
    def test_serializar_palavras(self):
        self.assertEqual(service.serializar_palavras("RO, BJD"), ["RO", "BJD"])
        self.assertEqual(service.serializar_palavras(None), [])

    def test_snapshot_documento(self):
        from types import SimpleNamespace

        doc = SimpleNamespace(
            codigo="RO-EP.BR.01",
            titulo="Programação de Intervenções",
            categoria="ROTINA_OPERACIONAL",
            orgao_emissor="ONS",
            revisao="51",
            data_publicacao=None,
            vigencia_inicio=None,
            vigencia_fim=None,
            situacao="VIGENTE",
            status="PUBLICADO",
            tema="intervencoes",
            descricao="Descrição",
            palavras_chave="Intervenção, ONS",
            url_externa=None,
            arquivo_nome_original="RO-EP.BR.01_Rev.51.pdf",
            arquivo_tamanho=100,
            instalacoes=[SimpleNamespace(id_subestacao=2), SimpleNamespace(id_subestacao=1)],
        )
        snapshot = service._snapshot_documento(doc)
        self.assertEqual(snapshot["instalacoes_ids"], [1, 2])
        self.assertEqual(snapshot["palavras_chave"], ["Intervenção", "ONS"])
        self.assertEqual(snapshot["codigo"], "RO-EP.BR.01")


if __name__ == "__main__":
    unittest.main()
