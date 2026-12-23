"""O seletor do ICON desiste logo quando a máquina não alcança o DWD."""
import importlib.util
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

SPEC = importlib.util.spec_from_file_location("select_icon_run", Path(__file__).resolve().parents[1] / "icon" / "select_icon_run.py")
S = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(S)
STEPS = list(range(0, 49, 3))


class Resp:
    def __init__(self, status):
        self.status_code = status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class SelectIconRunTest(unittest.TestCase):
    def setUp(self):
        S._sem_resposta = 0

    def run_with(self, get):
        with mock.patch.object(requests.Session, "get", get), mock.patch.object(S.time, "sleep", lambda s: None):
            return S.check_run("20261222", "06", STEPS)

    def test_sem_conexao_para_logo(self):
        calls = []

        def get(_self, url, **_):
            calls.append(url)
            time.sleep(0.001)
            raise requests.ConnectTimeout("sem rota")

        with self.assertRaises(SystemExit) as ctx:
            self.run_with(get)
        self.assertIn("sem conexão", str(ctx.exception))
        self.assertLess(len(calls), 400)  # antes: 4 x 1207

    def test_rodada_incompleta_continua_sendo_rejeitada(self):
        ok, reason = self.run_with(lambda _s, url, **_: Resp(404 if "PT048" in url else 206))
        self.assertFalse(ok)
        self.assertIn("PT048", reason)

    def test_falha_isolada_nao_derruba(self):
        def get(_self, url, **_):
            if "T_2M" in url and "RELHUM" not in url and "PT000" in url:
                raise requests.ConnectionError("queda isolada")
            return Resp(206)

        ok, _ = self.run_with(get)
        self.assertFalse(ok)

    def test_rodada_completa(self):
        self.assertTrue(self.run_with(lambda _s, url, **_: Resp(206))[0])


if __name__ == "__main__":
    unittest.main()
