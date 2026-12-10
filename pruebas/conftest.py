"""Lo que comparten todas las pruebas de pytest."""
import os

import pytest

from ayuda import CA, Cliente

# Las llamadas a la API (playwright.request) las hace el proceso de Node de Playwright:
# con esto confía en nuestra CA y verifica los certificados de verdad.
os.environ.setdefault("NODE_EXTRA_CA_CERTS", CA)


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    # El navegador de las pruebas no tiene instalada nuestra CA de desarrollo, así que
    # ahí no se verifica el certificado. Lo verifican test_tls.py y las llamadas a la API.
    return {**browser_context_args, "ignore_https_errors": True}


@pytest.fixture(scope="session")
def api(playwright):
    """Para llamar a la API sin navegador."""
    contexto = playwright.request.new_context()
    yield contexto
    contexto.dispose()


@pytest.fixture(scope="session")
def teatro(api):
    return Cliente(api, "teatro-avenida")


@pytest.fixture(scope="session")
def club(api):
    return Cliente(api, "club-atletico")


def pytest_configure(config):
    config.addinivalue_line("markers", "fallas: tiran piezas del sistema (se saltean con -m 'not fallas')")
