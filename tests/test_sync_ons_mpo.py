"""Testes unitários (sem banco/rede) do script de sincronização MPO/ONS."""

import unittest

from scripts import sync_ons_mpo as sync


def _item(**extras):
    base = {
        "MpoCodigo": "RT-OI.BR",
        "MpoAssunto": "Elaboração de Instruções de Operação",
        "MpoSituacao": "Vigente",
        "OData__Revision": "42",
        "MpoVigencia": "2026-10-16T08:00:00Z",
        "MpoVigenciaProgramada": None,
        "Modified": "2026-10-16T09:00:00Z",
        "MpoAgentesAssinantes": "CNOS,ONS",
        "MpoAlteradosPelasMops": "MOP/ONS 136-S/2026",
        "FileLeafRef": "RT-OI.BR_Rev.42.pdf",
        "FileDirRef": (
            "/MPO/Documento Normativo/7. Referências Técnicas/"
            "7.7. Operação de Instalações"
        ),
        "FileRef": (
            "/MPO/Documento Normativo/7. Referências Técnicas/"
            "7.7. Operação de Instalações/RT-OI.BR_Rev.42.pdf"
        ),
    }
    base.update(extras)
    return base


class SelecaoEscopoTests(unittest.TestCase):
    def test_escopo_relacionados_inclui_rialma_instalacao_area_e_extras(self):
        itens = [
            _item(MpoCodigo="RO-AN.BR.01", MpoAgentesAssinantes="Rialma V,CNOS"),
            _item(MpoCodigo="IO-OI.NE.BRT", MpoAssunto="SE Barreiras III"),
            _item(MpoCodigo="IO-ON.NE.5NE", MpoAssunto="Área Nordeste"),
            _item(MpoCodigo="RT-RR.BR", MpoAssunto="Referência técnica"),
            _item(MpoCodigo="IO-OI.SE.OUTRA", MpoAssunto="Outra instalação"),
        ]
        codigos = [sync.codigo_do_item(i) for i in sync.selecionar_itens(itens)]
        self.assertEqual(
            codigos,
            ["IO-OI.NE.BRT", "IO-ON.NE.5NE", "RO-AN.BR.01", "RT-RR.BR"],
        )

    def test_escopo_relacionados_nao_pega_agente_sem_relacao(self):
        itens = [
            _item(
                MpoCodigo="IO-OI.NE.OUTRA",
                MpoAgentesAssinantes="Cemig,CNOS",
            )
        ]
        self.assertEqual(sync.selecionar_itens(itens), [])

    def test_escopo_todos_inclui_catalogo_vigente(self):
        itens = [
            _item(MpoCodigo="IO-OI.NE.OUTRA", MpoAgentesAssinantes="Cemig"),
            _item(MpoCodigo="IO-OI.NE.VELHA", MpoSituacao="Cancelado"),
        ]
        selecionados = sync.selecionar_itens(itens, "todos")
        self.assertEqual([i["MpoCodigo"] for i in selecionados], ["IO-OI.NE.OUTRA"])

    def test_codigo_duplicado_e_ignorado(self):
        item = _item(MpoCodigo="RT-OI.BR")
        self.assertEqual(len(sync.selecionar_itens([item, dict(item)], "todos")), 1)

    def test_escopo_invalido(self):
        with self.assertRaises(ValueError):
            sync.selecionar_itens([], "invalido")


class CatalogoDocumentalTests(unittest.TestCase):
    def test_categorias_por_prefixo(self):
        self.assertEqual(sync.categoria_documental("IO-OI.NE.BRT"), "INSTRUCAO_OPERACAO")
        self.assertEqual(sync.categoria_documental("RO-EP.BR.02"), "ROTINA_OPERACIONAL")
        self.assertEqual(sync.categoria_documental("CD-CT.BR.01"), "PROCEDIMENTO_REDE_ONS")
        self.assertEqual(sync.categoria_documental("RT-OI.BR"), "PROCEDIMENTO_REDE_ONS")
        self.assertEqual(sync.categoria_documental("AO-CE.SE.5MG"), "PROCEDIMENTO_REDE_ONS")
        self.assertEqual(
            sync.categoria_documental("AO–CJ.CO.UHSF"), "PROCEDIMENTO_REDE_ONS"
        )

    def test_info_modulo_extrai_submodulo(self):
        pasta = (
            "/MPO/Documento Normativo/3. Instruções de Operação - SM 5.12/"
            "3.7. Operação de Instalações/3.7.3. Nordeste"
        )
        self.assertEqual(sync.info_modulo(pasta), ("Instruções de Operação", "5.12"))

    def test_info_modulo_sem_submodulo(self):
        pasta = "/MPO/Documento Normativo/7. Referências Técnicas/7.7. Operação"
        self.assertEqual(sync.info_modulo(pasta), ("Referências Técnicas", None))

    def test_url_ons_codifica_segmentos(self):
        url = sync.montar_url_ons(
            "/MPO/Documento Normativo/3. Instruções de Operação - SM 5.12/"
            "IO-OI.NE.BRT_Rev.03.pdf"
        )
        self.assertTrue(url.startswith("https://www.ons.org.br/%2FMPO%2F"))
        self.assertIn("%20", url)
        self.assertIn("%C3%A7", url)
        self.assertTrue(url.endswith("IO-OI.NE.BRT_Rev.03.pdf"))

    def test_url_ons_vazia(self):
        self.assertIsNone(sync.montar_url_ons(None))
        self.assertIsNone(sync.montar_url_ons("   "))


class InstalacoesTests(unittest.TestCase):
    def test_instalacao_especifica(self):
        self.assertEqual(sync.instalacoes_do_documento("IO-OI.NE.BRT"), ["SE BRT"])
        self.assertIn(
            "SE BJD", sync.instalacoes_do_documento("IO-OI.NE.BJD")
        )
        self.assertIn(
            "LT GOR-BJD C3", sync.instalacoes_do_documento("IO-OI.NE.BJD")
        )

    def test_area_nordeste(self):
        instalacoes = sync.instalacoes_do_documento("IO-ON.NE.5NE")
        self.assertIn("SE BJD", instalacoes)
        self.assertIn("SE BRT", instalacoes)
        self.assertIn("LT BJD-JAB C1", instalacoes)

    def test_area_sene(self):
        self.assertEqual(
            sync.instalacoes_do_documento("CD-CT.SENE.02"),
            ["SE BJD", "SE JAB", "LT BJD-JAB C1", "LT BJD-JAB C2"],
        )

    def test_area_minas_gerais_sem_instalacao_local(self):
        self.assertEqual(sync.instalacoes_do_documento("AO-CE.SE.5MG"), [])

    def test_documento_nacional_todas_ativas(self):
        self.assertEqual(sync.instalacoes_do_documento("RO-EP.BR.02"), sync.TODAS_ATIVAS)
        self.assertEqual(sync.instalacoes_do_documento("RT-OI.BR"), sync.TODAS_ATIVAS)


class TemaEPalavrasChaveTests(unittest.TestCase):
    def test_temas_por_titulo(self):
        self.assertEqual(
            sync.inferir_tema("Recomposição da Interligação Sudeste / Nordeste"),
            "recomposicao_linhas",
        )
        self.assertEqual(
            sync.inferir_tema("Recomposição da SE Exemplo"),
            "recomposicao_subestacoes",
        )
        self.assertEqual(
            sync.inferir_tema("Execução do Programa Diário de Intervenções"),
            "intervencoes",
        )
        self.assertEqual(
            sync.inferir_tema("Consistência dos Dados de Perturbações"),
            "perturbacoes",
        )
        self.assertEqual(
            sync.inferir_tema("Comunicação por Mensagem de Texto na Operação"),
            "comunicacao_operacional",
        )
        self.assertIsNone(sync.inferir_tema("Cadastro de Equipamentos"))

    def test_palavras_chave_incluem_ons_ria_e_area(self):
        chaves = sync.montar_palavras_chave(
            "IO-OC.NE.5NE",
            "Instruções de Operação",
            "5.12",
            "Rialma V,CNOS",
        )
        self.assertIn("ONS", chaves)
        self.assertIn("Submódulo 5.12", chaves)
        self.assertIn("Área 500 kV Nordeste", chaves)
        self.assertIn("Rialma V", chaves)
        self.assertEqual(len(chaves), len({c.lower() for c in chaves}))


class MotivoRevisaoTests(unittest.TestCase):
    def test_extrai_motivo_com_marcadores(self):
        texto = (
            "Capa\nMOTIVO DA REVISÃO:\n•\nItem um\ncontinuação.\n"
            "•\nItem dois.\nLISTA DE DISTRIBUIÇÃO\nCNOS\n"
        )
        self.assertEqual(
            sync.extrair_motivo_revisao(texto),
            "Item um continuação. Item dois",
        )

    def test_extrai_motivo_com_hifen(self):
        texto = "MOTIVO DA REVISÃO\n- Ajuste de texto.\nLISTA DE DISTRIBUIÇÃO\n"
        self.assertEqual(sync.extrair_motivo_revisao(texto), "Ajuste de texto")

    def test_extrai_motivo_no_plural(self):
        texto = "MOTIVOS DA REVISÃO\n•\nCorreções de texto.\nLISTA DE DISTRIBUIÇÃO\n"
        self.assertEqual(sync.extrair_motivo_revisao(texto), "Correções de texto")

    def test_sem_motivo_retorna_none(self):
        self.assertIsNone(sync.extrair_motivo_revisao("Documento sem a seção"))
        self.assertIsNone(sync.extrair_motivo_revisao(None))

    def test_trunca_motivo_longo(self):
        texto = "MOTIVO DA REVISÃO\n- " + ("palavra " * 300)
        motivo = sync.extrair_motivo_revisao(texto, limite=80)
        self.assertLessEqual(len(motivo), 83)
        self.assertTrue(motivo.endswith("..."))


class MetadadosTests(unittest.TestCase):
    def test_metadados_completos(self):
        item = _item(
            MpoCodigo="IO-OI.NE.BRT",
            MpoAssunto="  Procedimentos Sistêmicos para a Operação da SE Barreiras III ",
            OData__Revision="03",
            MpoVigencia="2026-06-08T03:00:37Z",
            MpoAgentesAssinantes="CNOS,COSR-NE,Echoenergia",
            MpoAlteradosPelasMops=None,
            FileLeafRef="IO-OI.NE.BRT_Rev.03.pdf",
            FileDirRef=(
                "/MPO/Documento Normativo/3. Instruções de Operação - SM 5.12/"
                "3.7. Operação de Instalações/3.7.3. Nordeste"
            ),
            FileRef=(
                "/MPO/Documento Normativo/3. Instruções de Operação - SM 5.12/"
                "3.7. Operação de Instalações/3.7.3. Nordeste/"
                "IO-OI.NE.BRT_Rev.03.pdf"
            ),
        )
        meta = sync.montar_metadados(item, motivo="Adequação da Instrução.")
        self.assertEqual(meta["codigo"], "IO-OI.NE.BRT")
        self.assertEqual(
            meta["titulo"], "Procedimentos Sistêmicos para a Operação da SE Barreiras III"
        )
        self.assertEqual(meta["categoria"], "INSTRUCAO_OPERACAO")
        self.assertEqual(meta["revisao"], "03")
        self.assertEqual(meta["data_publicacao"], "2026-06-08")
        self.assertEqual(meta["vigencia_inicio"], "2026-06-08")
        self.assertEqual(meta["situacao"], "VIGENTE")
        self.assertEqual(meta["status"], "PUBLICADO")
        self.assertEqual(meta["instalacoes"], ["SE BRT"])
        self.assertTrue(meta["url_externa"].startswith("https://www.ons.org.br/%2F"))
        self.assertIn('"Procedimentos Sistêmicos', meta["descricao"])
        self.assertIn("Revisão 03", meta["descricao"])
        self.assertIn("08/06/2026", meta["descricao"])
        self.assertIn("Motivo da revisão: Adequação da Instrução.", meta["descricao"])
        self.assertIn("BRT", meta["palavras_chave"])

    def test_vigencia_usa_fallback_programada(self):
        item = _item(
            MpoCodigo="CD-CT.BR.01",
            MpoVigencia=None,
            MpoVigenciaProgramada="2026-10-13T13:12:08Z",
            Modified="2026-10-13T13:45:08Z",
            MpoAgentesAssinantes="CNOS,Rialma V",
        )
        meta = sync.montar_metadados(item)
        self.assertEqual(meta["vigencia_inicio"], "2026-10-13")
        self.assertIn("MOP/ONS 136-S/2026", meta["descricao"])
        self.assertIn("Rialma V", meta["palavras_chave"])

    def test_mop_alteradora_aparece_na_descricao(self):
        item = _item(
            MpoAlteradosPelasMops="MOP/ONS 136-S/2026, MOP/ONS 423-R/2026",
            MpoAgentesAssinantes="Rialma V",
        )
        meta = sync.montar_metadados(item)
        self.assertEqual(sync.lista_mops(item), ["MOP/ONS 136-S/2026", "MOP/ONS 423-R/2026"])
        self.assertIn(
            "Alterado pela(s) MOP(s): MOP/ONS 136-S/2026, MOP/ONS 423-R/2026.",
            meta["descricao"],
        )
        self.assertIn("Rialma V", meta["palavras_chave"])

    def test_codigo_ausente(self):
        with self.assertRaises(ValueError):
            sync.montar_metadados(_item(MpoCodigo=""))


if __name__ == "__main__":
    unittest.main()
