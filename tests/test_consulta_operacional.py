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


class EmbeddingTests(unittest.TestCase):
    def test_vetor_deterministico_com_dimensao_e_norma(self):
        a = service.gerar_vetor_embedding("Recomposição da LT 500 kV BJD–Jaíba")
        b = service.gerar_vetor_embedding("Recomposição da LT 500 kV BJD–Jaíba")
        self.assertEqual(len(a), service.EMBEDDING_DIMENSAO)
        self.assertEqual(a, b)
        norma = sum(valor * valor for valor in a) ** 0.5
        self.assertAlmostEqual(norma, 1.0, places=5)
        self.assertTrue(any(valor != 0 for valor in a))

    def test_vetor_vazio_retorna_zeros(self):
        vetor = service.gerar_vetor_embedding("")
        self.assertEqual(len(vetor), service.EMBEDDING_DIMENSAO)
        self.assertTrue(all(valor == 0 for valor in vetor))

    def test_serializacao_roundtrip(self):
        vetor = service.gerar_vetor_embedding("Desligamento total da SE Gentio do Ouro")
        payload = service.serializar_embedding(vetor)
        objeto = __import__("json").loads(payload)
        self.assertEqual(objeto["modelo"], service.EMBEDDING_MODELO)
        self.assertEqual(objeto["dim"], service.EMBEDDING_DIMENSAO)
        self.assertIn("vetor", objeto)
        decodificado = service.decodificar_embedding(payload)
        self.assertEqual(len(decodificado), service.EMBEDDING_DIMENSAO)
        self.assertGreater(service.similaridade_cosseno(vetor, decodificado), 0.99)

    def test_payload_invalido_retorna_none(self):
        self.assertIsNone(service.decodificar_embedding(None))
        self.assertIsNone(service.decodificar_embedding(""))
        self.assertIsNone(service.decodificar_embedding("{}"))
        self.assertIsNone(
            service.decodificar_embedding(
                '{"modelo":"hash-v1","dim":4,"escala":1,"vetor":"%%%"}'
            )
        )

    def test_similaridade_cosseno_casos_basicos(self):
        self.assertAlmostEqual(
            service.similaridade_cosseno([1.0, 0.0], [1.0, 0.0]), 1.0
        )
        self.assertAlmostEqual(
            service.similaridade_cosseno([1.0, 0.0], [0.0, 1.0]), 0.0
        )
        self.assertEqual(service.similaridade_cosseno([1.0], [1.0, 2.0]), 0.0)
        self.assertEqual(service.similaridade_cosseno([0.0, 0.0], [1.0, 0.0]), 0.0)

    def test_textos_relacionados_tem_maior_similaridade(self):
        consulta = service.gerar_vetor_embedding("Desligamento total da SE Gentio do Ouro")
        relacionado = service.gerar_vetor_embedding(
            "Procedimentos após desligamento total da instalação SE Gentio do Ouro"
        )
        distante = service.gerar_vetor_embedding(
            "Cadastro de limites operacionais de linhas de transmissão"
        )
        self.assertGreater(
            service.similaridade_cosseno(consulta, relacionado),
            service.similaridade_cosseno(consulta, distante),
        )


class TrechosPaginadosTests(unittest.TestCase):
    def test_paginas_curtas_sao_agrupadas_mantendo_intervalo(self):
        paginas = [
            "Página um com procedimento inicial.",
            "   ",
            "Página três com desligamento total.",
        ]
        blocos = service.gerar_trechos_paginados(
            paginas, tamanho=1200, sobreposicao=100
        )
        self.assertEqual(len(blocos), 1)
        self.assertIn("procedimento inicial", blocos[0][0])
        self.assertIn("desligamento total", blocos[0][0])
        self.assertEqual((blocos[0][1], blocos[0][2]), (1, 3))

    def test_paginas_separadas_quando_excedem_tamanho(self):
        paginas = [
            "Página um\n" + ("A" * 30),
            "B" * 40,
        ]
        blocos = service.gerar_trechos_paginados(
            paginas, tamanho=40, sobreposicao=10
        )
        self.assertGreaterEqual(len(blocos), 2)
        self.assertEqual((blocos[0][1], blocos[0][2]), (1, 1))
        self.assertTrue(all(fim <= 2 for _, _, fim in blocos))
        self.assertEqual((blocos[-1][1], blocos[-1][2]), (2, 2))

    def test_paragrafo_longo_recebe_pagina_correta(self):
        texto = " ".join(f"palavra{i}" for i in range(120))
        blocos = service.gerar_trechos_paginados(
            ["", texto], tamanho=120, sobreposicao=20
        )
        self.assertGreater(len(blocos), 1)
        self.assertTrue(all(inicio == 2 and fim == 2 for _, inicio, fim in blocos))

    def test_paginas_documento_por_form_feed(self):
        from types import SimpleNamespace

        doc = SimpleNamespace(
            arquivo_caminho=None,
            arquivo_nome_armazenado=None,
            conteudo_rag="Primeira página.\fSegunda página.",
            descricao=None,
        )
        with patch.object(service, "PASTA_UPLOADS", Path(tempfile.gettempdir())):
            paginas = service._paginas_documento(doc)
        self.assertEqual(paginas, ["Primeira página.", "Segunda página."])


class ExtracaoPdfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import pymupdf as fitz  # type: ignore

            cls.fitz = fitz
        except Exception:  # pragma: no cover
            try:
                import fitz  # type: ignore

                cls.fitz = fitz
            except Exception:  # pragma: no cover
                cls.fitz = None

    def test_pdf_inexistente_retorna_lista_vazia(self):
        self.assertEqual(
            service.extrair_paginas_pdf(caminho=Path(tempfile.gettempdir()) / "nao_existe_x.pdf"),
            [],
        )

    def test_extrai_texto_por_pagina(self):
        if self.fitz is None:  # pragma: no cover
            self.skipTest("PyMuPDF não disponível")
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "teste.pdf"
            documento = self.fitz.open()
            pagina1 = documento.new_page()
            pagina1.insert_text((72, 72), "Pagina um operacional")
            pagina2 = documento.new_page()
            pagina2.insert_text((72, 72), "Pagina dois desligamento")
            documento.save(str(caminho))
            documento.close()
            paginas = service.extrair_paginas_pdf(caminho=caminho)
            self.assertEqual(len(paginas), 2)
            self.assertIn("Pagina um operacional", paginas[0])
            self.assertIn("Pagina dois desligamento", paginas[1])


class PontuacaoLexicalRagTests(unittest.TestCase):
    def test_prefixo_flexivel_casa_recomposicao(self):
        termos = service._termos_rag("Como recompor a SE?")
        self.assertIn("recompor", termos)
        padroes = service._compilar_padroes_rag(termos)
        score, _bruto, casados = service._pontuar_lexical_rag(
            "5. RECOMPOSIÇÃO APÓS DESLIGAMENTO TOTAL DA INSTALAÇÃO",
            termos,
            titulo="Procedimentos Sistêmicos",
            padroes=padroes,
        )
        self.assertGreater(score, 0)
        self.assertGreaterEqual(casados, 1)

    def test_codigo_ons_casa_variante_e_bonus(self):
        padroes = service._compilar_padroes_rag(["io.pm"])
        score_com, _b, casados_com = service._pontuar_lexical_rag(
            "Conforme IO-PM.NE.5NE, executar a manobra.",
            ["io.pm"],
            padroes=padroes,
        )
        self.assertEqual(casados_com, 1)
        score_bonus, _b2, _c2 = service._pontuar_lexical_rag(
            "Conforme IO-PM.NE.5NE, executar a manobra.",
            ["io.pm"],
            codigo="IO-PM.NE.5NE",
            consulta="Ver IO-PM.NE.5NE",
            padroes=padroes,
        )
        self.assertGreater(score_com, 0)
        self.assertGreater(score_bonus, score_com)

    def test_normalizacao_rag_remove_acentos_e_travessao(self):
        self.assertEqual(
            service._normalizar_com_travessao("  BJD–Jaíba  Ação  "),
            "bjd-jaiba acao",
        )
        self.assertTrue(
            service._texto_casa_termos_rag(
                "Subestação Bom Jesus da Lapa", ["bom jesus"]
            )
        )
        self.assertFalse(
            service._texto_casa_termos_rag("Outro texto qualquer", ["inexistente"])
        )

    def test_termos_rag_ignora_stopwords_de_pergunta(self):
        self.assertEqual(
            service._termos_rag("Como tratar falta de comunicação operacional?"),
            ["falta", "comunicacao", "operacional"],
        )
        self.assertIn("se", service._termos_rag("Desligamento da SE GOR"))

    def test_formas_termo_sql_usa_prefixo_sem_redundancia(self):
        self.assertEqual(service._formas_termo_rag("recompor"), ["recom"])
        self.assertEqual(service._formas_termo_rag("lt"), ["lt"])
        self.assertEqual(
            service._formas_termo_rag("io.pm"), ["io.pm", "io-pm"]
        )


class BuscaRagFallbackTests(unittest.TestCase):
    def test_consulta_sem_termos_uteis_retorna_fallback(self):
        from unittest.mock import MagicMock

        db = MagicMock()
        resposta = service.buscar_trechos_rag(db, None, "Como qual?")
        self.assertEqual(resposta.total, 0)
        self.assertEqual(resposta.trechos, [])
        self.assertIsNotNone(resposta.mensagem)
        self.assertIn("Informe uma pergunta", resposta.mensagem)
        self.assertIn("não substitui", resposta.aviso)

    def test_filtros_sem_documentos_retornam_fallback(self):
        from unittest.mock import MagicMock

        db = MagicMock()
        with patch.object(service, "_metadados_rag", return_value=({}, {})):
            resposta = service.buscar_trechos_rag(
                db,
                None,
                "Desligamento total da SE GOR",
                categoria="ROTINA_OPERACIONAL",
            )
        self.assertEqual(resposta.total, 0)
        self.assertIsNotNone(resposta.mensagem)
        self.assertIn("filtros informados", resposta.mensagem)
        db.query.assert_not_called()

    def test_opcoes_rag_sem_embeddings_usa_modo_lexical(self):
        from unittest.mock import MagicMock

        db = MagicMock()
        db.query.return_value.filter.return_value.scalar.return_value = 0
        opcoes = service.obter_opcoes(db)
        self.assertTrue(opcoes.rag.habilitado)
        self.assertEqual(opcoes.rag.modo, "lexical")

    def test_opcoes_rag_com_embeddings_usa_modo_hibrido(self):
        from unittest.mock import MagicMock

        db = MagicMock()
        db.query.return_value.filter.return_value.scalar.return_value = 10
        opcoes = service.obter_opcoes(db)
        self.assertTrue(opcoes.rag.habilitado)
        self.assertEqual(opcoes.rag.modo, "hibrido_lexical_semantico")

    def test_opcoes_sem_db_mantem_preparacao(self):
        opcoes = service.obter_opcoes(None)
        self.assertFalse(opcoes.rag.habilitado)
        self.assertEqual(opcoes.rag.modo, "preparacao")


if __name__ == "__main__":
    unittest.main()
