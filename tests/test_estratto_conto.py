"""Test per l'import dell'estratto conto e le ricariche via bonifico."""

import io
import re
from datetime import date, timedelta

import psycopg2
from werkzeug.security import generate_password_hash

from tests.conftest import DB_HOST, TEST_DB, get_csrf_token


def _connect():
    conn = psycopg2.connect(dbname=TEST_DB, host=DB_HOST)
    conn.autocommit = True
    return conn


def _crea_utente(cur, username, attivo=True):
    cur.execute(
        "INSERT INTO utenti (username, password, email, attivo)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (username, generate_password_hash('pw'), '{0}@test.it'.format(username), attivo),
    )
    return cur.fetchone()[0]


def _imposta_configurazione(cur):
    cur.execute("""
        INSERT INTO configurazione_estratto_conto
            (id, colonna_data, colonna_causale, colonna_importo,
             formato_data, separatore_csv, decimale_virgola, encoding)
        VALUES (1, 'Data', 'Causale', 'Importo', '%d/%m/%Y', ';', true, 'utf-8')
    """)


def _csv(righe):
    """righe: lista di (data, causale, importo) come stringhe già nel
    formato/separatore atteso dalla configurazione di test."""
    testo = 'Data;Causale;Importo\n' + '\n'.join(';'.join(r) for r in righe)
    return io.BytesIO(testo.encode('utf-8'))


def _upload(client, righe):
    token = get_csrf_token(client, '/estratto-conto/importa')
    return client.post(
        '/estratto-conto/importa',
        data={
            'estratto': (_csv(righe), 'estratto.csv'),
            'csrf_token': token,
        },
        content_type='multipart/form-data',
    )


def test_dichiara_raggiungibile_senza_stripe_configurato(login_moderatore, moderatore):
    """pagamenti_bp non è registrato senza STRIPE_SECRET_KEY (mai impostata
    nei test): estratto_conto deve restare raggiungibile comunque, essendo
    un blueprint sempre registrato."""
    client = login_moderatore
    token = get_csrf_token(client, '/estratto-conto/dichiara')
    resp = client.post(
        '/estratto-conto/dichiara', data={'importo': '30', 'csrf_token': token}
    )
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stato, importo FROM ricariche_esterne"
            " WHERE provider = 'bonifico' AND id_utente = %s",
            (moderatore['id'],),
        )
        row = cur.fetchone()
    conn.close()
    assert row is not None
    assert row[0] == 'creato'
    assert float(row[1]) == 30.0


def test_configurazione_upsert(login_moderatore):
    client = login_moderatore
    token = get_csrf_token(client, '/estratto-conto/configurazione')
    resp = client.post(
        '/estratto-conto/configurazione',
        data={
            'colonna_data': 'Data valuta',
            'colonna_causale': 'Causale',
            'colonna_importo': 'Importo',
            'formato_data': '%d/%m/%Y',
            'separatore_csv': ';',
            'encoding': 'utf-8',
            'decimale_virgola': '1',
            'csrf_token': token,
        },
    )
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            'SELECT colonna_data, decimale_virgola'
            ' FROM configurazione_estratto_conto WHERE id = 1'
        )
        row = cur.fetchone()
    conn.close()
    assert row == ('Data valuta', True)


def test_configurazione_richiede_moderatore(client):
    conn = _connect()
    with conn.cursor() as cur:
        _crea_utente(cur, 'gasista1')
    conn.close()

    token = get_csrf_token(client, '/auth/login')
    resp = client.post(
        '/auth/login',
        data={'username': 'gasista1', 'password': 'pw', 'csrf_token': token},
    )
    assert resp.status_code == 302, resp.data

    resp = client.get('/estratto-conto/configurazione')
    assert resp.status_code == 403


def test_importa_senza_configurazione_redirige(login_moderatore):
    resp = login_moderatore.get('/estratto-conto/importa')
    assert resp.status_code == 302
    assert '/estratto-conto/configurazione' in resp.headers['Location']


def test_importa_scarta_righe_malformate_senza_abortire(login_moderatore):
    """ Una riga con importo non conforme non deve bloccare l'import delle
    altre righe valide nello stesso file (punto 2). """
    client = login_moderatore
    conn = _connect()
    with conn.cursor() as cur:
        _imposta_configurazione(cur)
        cur.execute("INSERT INTO tipologie_movimenti (id, nome) VALUES (1, 'versamento')")
        _crea_utente(cur, 'buonagente')
    conn.close()

    token = get_csrf_token(client, '/estratto-conto/importa')
    testo = (
        'Data;Causale;Importo\n'
        '24/08/2026;bonifico buonagente mensile;18,50\n'
        '24/08/2026;riga rotta;non-un-numero\n'
    )
    resp = client.post(
        '/estratto-conto/importa',
        data={
            'estratto': (io.BytesIO(testo.encode('utf-8')), 'estratto.csv'),
            'csrf_token': token,
        },
        content_type='multipart/form-data'
    )
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute('SELECT COUNT(*) FROM righe_estratto_conto')
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT stato FROM righe_estratto_conto WHERE importo = 18.50")
        assert cur.fetchone()[0] == 'accreditato'
    conn.close()


def test_importa_causale_normalizzata_non_duplica(login_moderatore):
    """ Stessa operazione con causale leggermente diversa (spazi/maiuscole)
    tra due import non viene reinserita (punto 1, dedup). """
    client = login_moderatore
    conn = _connect()
    with conn.cursor() as cur:
        _imposta_configurazione(cur)
        cur.execute("INSERT INTO tipologie_movimenti (id, nome) VALUES (1, 'versamento')")
        _crea_utente(cur, 'normalizzato')
    conn.close()

    resp = _upload(client, [('24/08/2026', 'Bonifico  normalizzato mensile', '18,50')])
    assert resp.status_code == 302, resp.data
    resp = _upload(client, [('24/08/2026', '  bonifico normalizzato   MENSILE', '18,50')])
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute('SELECT COUNT(*) FROM righe_estratto_conto')
        assert cur.fetchone()[0] == 1
    conn.close()


def test_importa_non_riaccredita_stesso_utente_importo_data(login_moderatore):
    """ Se lo stesso utente ha già un accredito con lo stesso importo nella
    stessa data valuta, una riga "nuova" (causale troppo diversa per il
    dedup) che risolverebbe allo stesso identico utente non viene
    accreditata in automatico: resta da verificare (punto 1, secondo
    controllo). """
    client = login_moderatore
    conn = _connect()
    with conn.cursor() as cur:
        _imposta_configurazione(cur)
        cur.execute("INSERT INTO tipologie_movimenti (id, nome) VALUES (1, 'versamento')")
        _crea_utente(cur, 'duevolte')
    conn.close()

    resp = _upload(client, [('24/08/2026', 'bonifico duevolte mensile', '18,50')])
    assert resp.status_code == 302, resp.data
    # Causale completamente diversa: non intercettata dal dedup sulla riga
    # grezza, ma stesso utente/importo/data_valuta del primo accredito.
    resp = _upload(client, [('24/08/2026', 'versamento SEPA rif. 998 duevolte', '18,50')])
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute('SELECT COUNT(*) FROM righe_estratto_conto')
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT stato, id_utente FROM righe_estratto_conto ORDER BY id")
        righe = cur.fetchall()
        assert righe[0][0] == 'accreditato'
        assert righe[1] == ('da_verificare', None)
    conn.close()


def test_importa_filtro_periodo_scarta_righe_fuori_range(login_moderatore):
    """ Con periodo='settimana', una riga con data_valuta molto vecchia
    viene ignorata e non finisce in righe_estratto_conto (punto 4). """
    client = login_moderatore
    conn = _connect()
    with conn.cursor() as cur:
        _imposta_configurazione(cur)
        cur.execute("INSERT INTO tipologie_movimenti (id, nome) VALUES (1, 'versamento')")
        _crea_utente(cur, 'vecchiobonifico')
    conn.close()

    token = get_csrf_token(client, '/estratto-conto/importa')
    ieri = (date.today() - timedelta(days=1)).strftime('%d/%m/%Y')
    testo = (
        'Data;Causale;Importo\n'
        '{0};bonifico recente;18,50\n'
        '01/01/2020;bonifico vecchissimo;9,00\n'
    ).format(ieri)
    resp = client.post(
        '/estratto-conto/importa',
        data={
            'estratto': (io.BytesIO(testo.encode('utf-8')), 'estratto.csv'),
            'periodo': 'settimana',
            'csrf_token': token,
        },
        content_type='multipart/form-data'
    )
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute('SELECT COUNT(*) FROM righe_estratto_conto')
        assert cur.fetchone()[0] == 1
        cur.execute('SELECT importo FROM righe_estratto_conto')
        assert float(cur.fetchone()[0]) == 18.50
    conn.close()


def test_configurazione_accetta_separatore_tabulazione(login_moderatore):
    """ La tabulazione è un'opzione valida di separatore CSV (punto 3). """
    client = login_moderatore
    token = get_csrf_token(client, '/estratto-conto/configurazione')
    resp = client.post(
        '/estratto-conto/configurazione',
        data={
            'colonna_data': 'Data',
            'colonna_causale': 'Causale',
            'colonna_importo': 'Importo',
            'formato_data': '%d/%m/%Y',
            'separatore_csv': '\t',
            'encoding': 'utf-8',
            'decimale_virgola': '1',
            'csrf_token': token,
        }
    )
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute('SELECT separatore_csv FROM configurazione_estratto_conto WHERE id = 1')
        assert cur.fetchone()[0] == '\t'
    conn.close()


def test_importa_scarta_automaticamente_pagamenti_aggregati(login_moderatore):
    """ Una riga con la firma testuale di una liquidazione aggregata
    Satispay viene inserita già 'scartato', non entra nel matching né nella
    coda di verifica manuale. """
    client = login_moderatore
    conn = _connect()
    with conn.cursor() as cur:
        _imposta_configurazione(cur)
        cur.execute("INSERT INTO tipologie_movimenti (id, nome) VALUES (1, 'versamento')")
        _crea_utente(cur, 'normale')
    conn.close()

    causale_satispay = (
        "Bonifico dall'estero satispay *SATISPAY EUROPE S.A."
        ' 019FC4D91FF9773781FC4211154AAE6D ASSOCIAZIONE GAS MALATESTA APS'
        ' SITE Data ordine: 03/08/2026 Localita ordinante: LUXEMBOURG'
        ' Ragione sociale ordinante: SATISPAY EUROPE S.A. Indirizzo'
        ' ordinante: BOULEVARD ROYAL ID_BONIFICO:'
        ' 019fc4d91ff9773781fc4211154aae6d'
    )
    righe = [
        ('24/08/2026', 'bonifico normale mensile', '18,50'),
        ('24/08/2026', causale_satispay, '250,00'),
    ]
    resp = _upload(client, righe)
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute('SELECT COUNT(*) FROM righe_estratto_conto')
        assert cur.fetchone()[0] == 2
        cur.execute(
            "SELECT stato, id_utente FROM righe_estratto_conto WHERE importo = 250.00"
        )
        assert cur.fetchone() == ('scartato', None)
        cur.execute(
            "SELECT COUNT(*) FROM righe_estratto_conto WHERE stato = 'da_verificare'"
        )
        assert cur.fetchone()[0] == 0  # solo la riga normale, e quella viene accreditata
    conn.close()

    resp = client.get('/estratto-conto/coda')
    assert b'SATISPAY' not in resp.data


def test_importa_matching_e_regressioni(login_moderatore, moderatore):
    """Scenario completo di import: dichiarazione+importo, causale da sola,
    riga ambigua, collisione RIC-<id> (regressione), utente disattivato
    (regressione), importo negativo scartato in parsing."""
    client = login_moderatore
    # Chi dichiara è chi ha fatto login: la fixture 'moderatore'.
    id_dichiarante = moderatore['id']

    conn = _connect()
    with conn.cursor() as cur:
        _imposta_configurazione(cur)
        # insert_movimento() usa tipologia=1 ('versamento'): _clean_db
        # tronca tipologie_movimenti a ogni test, i dati di bootstrap.sql
        # non sono applicati al DB di test, va seminato qui.
        cur.execute("INSERT INTO tipologie_movimenti (id, nome) VALUES (1, 'versamento')")
        id_causale = _crea_utente(cur, 'causalematch')
        id_ambiguo1 = _crea_utente(cur, 'ambiguo1')
        id_ambiguo2 = _crea_utente(cur, 'ambiguo2')
        id_ric = _crea_utente(cur, 'riccode')
        _crea_utente(cur, 'disattivato', attivo=False)
    conn.close()

    # Dichiarazione preventiva: 42.00€, nessun aiuto dalla causale.
    token = get_csrf_token(client, '/estratto-conto/dichiara')
    resp = client.post(
        '/estratto-conto/dichiara',
        data={'importo': '42.00', 'csrf_token': token},
    )
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        # Due dichiarazioni pendenti allo stesso importo: ambigua senza
        # aiuto dalla causale.
        cur.execute(
            "INSERT INTO ricariche_esterne (provider, provider_ref, id_utente, importo)"
            " VALUES ('bonifico', 'test-ambiguo-1', %s, 15.00)",
            (id_ambiguo1,),
        )
        cur.execute(
            "INSERT INTO ricariche_esterne (provider, provider_ref, id_utente, importo)"
            " VALUES ('bonifico', 'test-ambiguo-2', %s, 15.00)",
            (id_ambiguo2,),
        )
    conn.close()

    righe = [
        ('24/08/2026', 'versamento gas', '42,00'),  # dichiarazione+importo
        ('24/08/2026', 'bonifico causalematch mensile', '18,50'),  # solo causale
        ('24/08/2026', 'bonifico generico', '15,00'),  # ambigua
        # 'ric-<id>9' non è delimitato da confini di parola: non deve
        # combaciare con RIC-<id> (regressione sulla collisione trovata in
        # review, es. RIC-1 dentro RIC-12).
        ('24/08/2026', 'RIC-{0}9 pagamento'.format(id_ric), '77,00'),
        # utente disattivato: il suo username in causale non deve bastare
        # a farlo accreditare (get_utenti va filtrato su attivo).
        ('24/08/2026', 'versamento disattivato', '33,00'),
        ('24/08/2026', 'spesa fornitore', '-20,00'),  # uscita, va ignorata
    ]
    resp = _upload(client, righe)
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute('SELECT COUNT(*) FROM righe_estratto_conto')
        assert cur.fetchone()[0] == 5  # l'uscita non genera nessuna riga

        cur.execute(
            "SELECT stato, id_utente FROM righe_estratto_conto WHERE importo = 42.00"
        )
        assert cur.fetchone() == ('accreditato', id_dichiarante)

        cur.execute(
            "SELECT stato, id_utente FROM righe_estratto_conto WHERE importo = 18.50"
        )
        assert cur.fetchone() == ('accreditato', id_causale)

        cur.execute(
            "SELECT stato, id_utente FROM righe_estratto_conto WHERE importo = 15.00"
        )
        assert cur.fetchone() == ('da_verificare', None)

        cur.execute(
            "SELECT stato, id_utente FROM righe_estratto_conto WHERE importo = 77.00"
        )
        assert cur.fetchone() == ('da_verificare', None)

        cur.execute(
            "SELECT stato, id_utente FROM righe_estratto_conto WHERE importo = 33.00"
        )
        assert cur.fetchone() == ('da_verificare', None)

        cur.execute(
            'SELECT COUNT(*) FROM movimenti WHERE per_id_utente IN (%s, %s)',
            (id_dichiarante, id_causale),
        )
        n_movimenti_dopo_primo_import = cur.fetchone()[0]
        assert n_movimenti_dopo_primo_import == 2
    conn.close()

    # Ri-caricamento dello stesso file: nessuna riga duplicata, nessun
    # doppio accredito.
    resp = _upload(client, righe)
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute('SELECT COUNT(*) FROM righe_estratto_conto')
        assert cur.fetchone()[0] == 5
        cur.execute(
            'SELECT COUNT(*) FROM movimenti WHERE per_id_utente IN (%s, %s)',
            (id_dichiarante, id_causale),
        )
        assert cur.fetchone()[0] == n_movimenti_dopo_primo_import

        cur.execute(
            "SELECT id FROM righe_estratto_conto WHERE importo = 15.00"
        )
        id_riga_ambigua = cur.fetchone()[0]
        cur.execute(
            "SELECT id FROM righe_estratto_conto WHERE importo = 33.00"
        )
        id_riga_scarto = cur.fetchone()[0]
    conn.close()

    # Risoluzione manuale della riga ambigua: doppio submit non deve
    # accreditare due volte (provider_ref deterministico su id_riga).
    token = get_csrf_token(client, '/estratto-conto/coda')
    for _ in range(2):
        resp = client.post(
            '/estratto-conto/risolvi/{0}'.format(id_riga_ambigua),
            data={'id_utente': id_ambiguo1, 'csrf_token': token},
        )
        assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stato, id_utente FROM righe_estratto_conto WHERE id = %s",
            (id_riga_ambigua,),
        )
        assert cur.fetchone() == ('accreditato', id_ambiguo1)
        cur.execute(
            'SELECT COUNT(*) FROM movimenti WHERE per_id_utente = %s', (id_ambiguo1,)
        )
        assert cur.fetchone()[0] == 1

        # scarta: la riga non è una ricarica, nessun accredito.
    conn.close()

    resp = client.post(
        '/estratto-conto/scarta/{0}'.format(id_riga_scarto),
        data={'csrf_token': token},
    )
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stato, id_utente, id_movimento FROM righe_estratto_conto"
            " WHERE id = %s",
            (id_riga_scarto,),
        )
        assert cur.fetchone() == ('scartato', None, None)
    conn.close()


# --- Dichiarazioni pendenti visibili al gasista ----------------------------

def _dichiara(client, importo):
    token = get_csrf_token(client, '/estratto-conto/dichiara')
    resp = client.post('/estratto-conto/dichiara',
                       data={'importo': importo, 'csrf_token': token})
    assert resp.status_code == 302, resp.data


def _pendenti(client):
    """ Importi mostrati nella sezione delle dichiarazioni in attesa """
    html = client.get('/estratto-conto/dichiara').data.decode('utf8')
    if 'in attesa di accredito' not in html:
        return []
    sezione = html.split('in attesa di accredito', 1)[1]
    return re.findall(r'<b>([0-9.]+) &euro;</b>\s*dichiarato il', sezione)


def test_dichiara_mostra_pendenti_finche_non_accreditati(login_moderatore):
    """ Le dichiarazioni compaiono nella pagina finché l'import
    dell'estratto conto non le accredita, poi spariscono. """
    client = login_moderatore
    conn = _connect()
    with conn.cursor() as cur:
        _imposta_configurazione(cur)
        cur.execute("INSERT INTO tipologie_movimenti (id, nome) VALUES (1, 'versamento')")
    conn.close()

    assert _pendenti(client) == []
    _dichiara(client, '42')
    _dichiara(client, '10.50')
    assert _pendenti(client) == ['42.00', '10.50']

    resp = _upload(client, [('24/08/2026', 'versamento gas', '42,00')])
    assert resp.status_code == 302, resp.data
    assert _pendenti(client) == ['10.50']


def test_annulla_dichiarazione_solo_propria(login_moderatore, moderatore):
    """ Il gasista può annullare una propria dichiarazione pendente (non è
    più mostrata né candidata per l'abbinamento), ma non quella di un
    altro utente. """
    client = login_moderatore
    _dichiara(client, '25')
    conn = _connect()
    with conn.cursor() as cur:
        id_altro = _crea_utente(cur, 'altro')
        cur.execute(
            "INSERT INTO ricariche_esterne (provider, provider_ref, id_utente, importo)"
            " VALUES ('bonifico', 'dich-altro', %s, 25.00) RETURNING id",
            (id_altro,))
        id_dich_altro = cur.fetchone()[0]
        cur.execute(
            "SELECT id FROM ricariche_esterne WHERE id_utente = %s",
            (moderatore['id'],))
        id_dich_mia = cur.fetchone()[0]
    conn.close()

    token = get_csrf_token(client, '/estratto-conto/dichiara')
    for id_dich in (id_dich_altro, id_dich_mia):
        resp = client.post(
            '/estratto-conto/dichiara/{0}/annulla'.format(id_dich),
            data={'csrf_token': token})
        assert resp.status_code == 302, resp.data

    assert _pendenti(client) == []
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute("SELECT id, stato FROM ricariche_esterne ORDER BY id")
        stati = dict(cur.fetchall())
    conn.close()
    assert stati == {id_dich_mia: 'fallito', id_dich_altro: 'creato'}


def test_risolvi_manuale_chiude_la_dichiarazione_dell_utente(login_moderatore):
    """ Regressione: assegnando a mano dalla coda una riga a un utente che
    aveva dichiarato lo stesso importo, la sua dichiarazione restava
    'creato' per sempre (accreditata con un nuovo provider_ref 'riga-<id>'):
    risultava ancora in attesa e lo rendeva candidato per ogni futura riga
    dello stesso importo. Ora è la dichiarazione stessa a essere accreditata,
    e il doppio submit resta idempotente. """
    client = login_moderatore
    conn = _connect()
    with conn.cursor() as cur:
        _imposta_configurazione(cur)
        cur.execute("INSERT INTO tipologie_movimenti (id, nome) VALUES (1, 'versamento')")
        id_a = _crea_utente(cur, 'dichiarantea')
        id_b = _crea_utente(cur, 'dichiaranteb')
        for ref, id_u in (('dich-a', id_a), ('dich-b', id_b)):
            cur.execute(
                "INSERT INTO ricariche_esterne (provider, provider_ref, id_utente, importo)"
                " VALUES ('bonifico', %s, %s, 15.00)", (ref, id_u))
    conn.close()

    resp = _upload(client, [('24/08/2026', 'bonifico generico', '15,00')])
    assert resp.status_code == 302, resp.data
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute("SELECT id, stato FROM righe_estratto_conto")
        id_riga, stato = cur.fetchone()
    conn.close()
    assert stato == 'da_verificare'  # due dichiaranti: ambigua

    token = get_csrf_token(client, '/estratto-conto/coda')
    for _ in range(2):
        resp = client.post('/estratto-conto/risolvi/{0}'.format(id_riga),
                           data={'id_utente': id_a, 'csrf_token': token})
        assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id_utente, stato, provider_ref, id_movimento IS NOT NULL"
            " FROM ricariche_esterne ORDER BY id_utente")
        assert cur.fetchall() == [
            (id_a, 'completato', 'riga-{0}'.format(id_riga), True),
            (id_b, 'creato', 'dich-b', False),
        ]
        cur.execute('SELECT COUNT(*) FROM movimenti WHERE per_id_utente = %s', (id_a,))
        assert cur.fetchone()[0] == 1
    conn.close()
