"""Testes da listagem de OS por IDs (pagina de edicao em lote)."""

import unittest

from fastapi import HTTPException

from OS.ordem_de_servico import parse_ids_os


class ParseIdsOsTests(unittest.TestCase):
    def test_separa_por_virgula(self):
        self.assertEqual(parse_ids_os("10,20,30"), [10, 20, 30])

    def test_ignora_espacos(self):
        self.assertEqual(parse_ids_os(" 10 , 20 "), [10, 20])

    def test_remove_repetidos_mantendo_ordem(self):
        self.assertEqual(parse_ids_os("5,3,5,3,9"), [5, 3, 9])

    def test_ids_invalidos_retornam_400(self):
        with self.assertRaises(HTTPException) as contexto:
            parse_ids_os("10,abc")

        self.assertEqual(contexto.exception.status_code, 400)

    def test_lista_vazia_retorna_400(self):
        with self.assertRaises(HTTPException) as contexto:
            parse_ids_os(" , ")

        self.assertEqual(contexto.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
