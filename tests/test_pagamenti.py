"""Test per la commissione dei gateway di pagamento sulle ricariche,
configurabile in config/associazione.yaml (regole.commissione_gateway):
assorbita dall'associazione (default) o trattenuta dal credito del socio."""

import os
import re
from unittest.mock import patch

import psycopg2

from delek import create_app
from delek.controller.pagamenti import (
    annulla_pagamento,
    calcola_commissione,
    conferma_pagamento,
    registra_pagamento_creato,
)
from tests.conftest import DB_HOST, TEST_DB, get_csrf_token


def _connect():
    conn = psycopg2.connect(dbname=TEST_DB, host=DB_HOST)
    conn.autocommit = True
    return conn


def _a_carico_socio(app, valore):
    app.config['ASSOCIAZIONE']['regole']['commissione_gateway'][
        'a_carico_socio'
    ] = valore


def _prepara_versamenti():
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO tipologie_movimenti (id, nome)"
            " VALUES (1, 'versamento'), (5, 'rettifica')"
        )
    conn.close()


def _movimenti(id_utente):
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            'SELECT importo, descrizione FROM movimenti'
            ' WHERE per_id_utente = %s ORDER BY id',
            (id_utente,),
        )
        righe = [(float(i), d) for i, d in cur.fetchall()]
    conn.close()
    return righe


def test_default_commissione_assorbita_dall_associazione(app, moderatore):
    """Configurazione di default: il socio riceve l'intero importo."""
    _prepara_versamenti()
    with app.app_context():
        assert calcola_commissione('stripe', 100) == 0
        registra_pagamento_creato('stripe', 'cs_1', moderatore['id'], 100)
        assert conferma_pagamento('stripe', 'cs_1')
    assert _movimenti(moderatore['id']) == [
        (100.0, '[Ricarica stripe] Versamento automatico')
    ]


def test_commissione_a_carico_socio_tassi_e_soglia(app):
    _a_carico_socio(app, True)
    with app.app_context():
        assert calcola_commissione('stripe', 100) == 1.75  # 1,5% + 0,25
        assert calcola_commissione('satispay', 100) == 0.95  # 0,95%
        assert calcola_commissione('satispay', 10) == 0  # soglia gratuita
        assert calcola_commissione('bonifico', 100) == 0  # nessun tasso


def test_accredito_netto_e_storno_di_quanto_accreditato(app, moderatore):
    """Con commissione a carico del socio il credito è al netto; un
    rimborso storna quanto fu accreditato davvero, anche se nel frattempo
    la configurazione è cambiata."""
    _prepara_versamenti()
    _a_carico_socio(app, True)
    with app.app_context():
        registra_pagamento_creato('stripe', 'cs_2', moderatore['id'], 100)
        assert conferma_pagamento('stripe', 'cs_2')
        registra_pagamento_creato('bonifico', 'dich-1', moderatore['id'], 50)
        assert conferma_pagamento('bonifico', 'dich-1')

        _a_carico_socio(app, False)
        assert annulla_pagamento('stripe', 'cs_2', 'rimborso')

    assert _movimenti(moderatore['id']) == [
        (98.25, '[Ricarica stripe] Versamento automatico (netto commissione 1.75€)'),
        (50.0, '[Ricarica bonifico] Versamento automatico'),
        (-98.25, '[Ricarica stripe] Storno per rimborso'),
    ]


def test_anteprima_commissione_in_ricarica_solo_se_a_carico_socio(moderatore):
    """La pagina di ricarica mostra l'anteprima del credito netto (coi
    tassi configurati) solo quando la commissione è a carico del socio."""
    with patch.dict(os.environ, {'STRIPE_SECRET_KEY': 'sk_test_finto'}):
        app = create_app(local=True)
    app.config.update(TESTING=True)
    client = app.test_client()
    token = get_csrf_token(client, '/auth/login')
    resp = client.post(
        '/auth/login',
        data={
            'username': moderatore['username'],
            'password': moderatore['password'],
            'csrf_token': token,
        },
    )
    assert resp.status_code == 302, resp.data

    html = client.get('/pagamenti/ricarica').data.decode('utf8')
    assert 'data-anteprima' not in html
    assert 'al netto della commissione' not in html

    _a_carico_socio(app, True)
    html = client.get('/pagamenti/ricarica').data.decode('utf8')
    assert 'data-anteprima="stripe"' in html
    assert 'al netto della commissione' in html
    tassi = re.search(r'var COMMISSIONI = (\{.*\});', html).group(1)
    assert '"percentuale": 1.5' in tassi and '"fissa": 0.25' in tassi
