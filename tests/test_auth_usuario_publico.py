"""Testes do payload publico de usuario devolvido no login."""

import unittest
from types import SimpleNamespace

from auth.auth import usuario_publico


def _usuario(**kwargs):
    base = dict(
        id=1,
        nome="Vinicius Gama",
        email="vini.gama.15@gmail.com",
        role="admin",
        foto=None,
        id_subestacao_padrao=None,
        senha_hash="$2b$12$segredo",
        auth_version=0,
        ativo=True,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


class UsuarioPublicoTests(unittest.TestCase):
    def test_nao_expoe_senha_hash(self):
        payload = usuario_publico(_usuario())

        self.assertNotIn("senha_hash", payload)

    def test_mantem_campos_usados_pelo_frontend(self):
        payload = usuario_publico(_usuario(id=7, role="mantenedor"))

        self.assertEqual(payload["id"], 7)
        self.assertEqual(payload["email"], "vini.gama.15@gmail.com")
        self.assertEqual(payload["nome"], "Vinicius Gama")
        self.assertEqual(payload["role"], "mantenedor")
        self.assertIn("foto", payload)
        self.assertIn("id_subestacao_padrao", payload)


if __name__ == "__main__":
    unittest.main()
