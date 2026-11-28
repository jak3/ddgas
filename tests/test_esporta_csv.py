"""Test per i bottoni "Esporta CSV" / "Esporta ...".

Regressione: /stampa/esporta/tutti_dettagli ("Esporta in CSV" nella pagina
dei dettagli degli ordini in consegna oggi) andava in Errore 500 per
chiunque appena un produttore consegnava in giornata: il nome della
tabella era costruito come 'ordine_in_corso_%s' con il parametro passato
come stringa, cioè la query diventava 'ordine_in_corso_'1'' (errore di
sintassi). Verifica anche i permessi di tutti gli export e i casi limite
(elenchi vuoti, nessuna campagna tesseramenti) che davano Errore 500."""

import pytest
from werkzeug.security import generate_password_hash

from tests.conftest import _connect, TEST_DB, get_csrf_token


def _crea_utente(username, ruolo=None, referente_di=None, presidio=False):
    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO utenti (username, password, email, attivo,"
            " nome, cognome) VALUES (%s, %s, %s, true, 'Nome', 'Cognome')"
            " RETURNING id",
            (username, generate_password_hash('pw'), username + '@t.it'),
        )
        id_utente = cur.fetchone()[0]
        if ruolo:
            cur.execute(
                "INSERT INTO ruoli (nome, descrizione)" " VALUES (%s, '') RETURNING id",
                (ruolo,),
            )
            cur.execute(
                "INSERT INTO arruolati (id_ruolo, id_utente)" " VALUES (%s, %s)",
                (cur.fetchone()[0], id_utente),
            )
        if referente_di:
            cur.execute(
                "INSERT INTO referenze (id_produttore, id_utente)" " VALUES (%s, %s)",
                (referente_di, id_utente),
            )
        if presidio:
            cur.execute(
                "INSERT INTO presidi (giorno, id_utente)" " VALUES (now(), %s)",
                (id_utente,),
            )
    conn.close()
    return id_utente


def _ordine_in_consegna_oggi(id_produttore, id_utente):
    """Ordine aperto con consegna oggi e un collo ordinato da id_utente"""
    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO dettagli_ordini (id_produttore, scadenza, consegna)"
            " VALUES (%s, now() + interval '1 day', now())",
            (id_produttore,),
        )
        cur.execute(
            "INSERT INTO ordine_in_corso_{0}"
            " (id_utente, id_prodotto, colli_richiesti)"
            " VALUES (%s, 1, 2)".format(id_produttore),
            (id_utente,),
        )
    conn.close()


def _login(client, username):
    token = get_csrf_token(client, '/auth/login')
    resp = client.post(
        '/auth/login',
        data={'username': username, 'password': 'pw', 'csrf_token': token},
    )
    assert resp.status_code == 302, resp.data


PROFILI = {
    'moderatore': lambda p: dict(ruolo='moderatore'),
    'referente': lambda p: dict(ruolo='referente', referente_di=p),
    'presidiante': lambda p: dict(presidio=True),
    'nessun_ruolo': lambda p: {},
}

# url -> profili autorizzati
EXPORT = {
    '/stampa/esporta/dettagli/{p}/utenti': {'moderatore', 'referente', 'presidiante'},
    '/stampa/esporta/dettagli/{p}/generale': {'moderatore', 'referente', 'presidiante'},
    '/stampa/esporta/tutti_dettagli': {'moderatore', 'referente', 'presidiante'},
    '/listini/{p}/esporta': {'moderatore', 'referente'},
    '/auth/esporta/inattivi': {'moderatore'},
    '/movimenti/esporta': {'moderatore'},
    '/ordini/chiusi/esporta': {'moderatore'},
}


@pytest.mark.parametrize('profilo', PROFILI)
def test_permessi_export(client, produttore_con_listino, profilo):
    p = produttore_con_listino
    id_utente = _crea_utente('u1', **PROFILI[profilo](p))
    _ordine_in_consegna_oggi(p, id_utente)
    _login(client, 'u1')

    for url, autorizzati in EXPORT.items():
        resp = client.get(url.format(p=p))
        atteso = 200 if profilo in autorizzati else 403
        assert resp.status_code == atteso, (profilo, url, resp.status_code)
        if atteso == 200:
            assert resp.mimetype == 'text/csv', url


def test_esporta_tutti_dettagli_contenuto(client, produttore_con_listino):
    p = produttore_con_listino
    id_utente = _crea_utente('lisa', presidio=True)
    _ordine_in_consegna_oggi(p, id_utente)
    _login(client, 'lisa')

    resp = client.get('/stampa/esporta/tutti_dettagli')

    assert resp.status_code == 200
    righe = resp.data.decode('utf8').splitlines()
    assert righe[0].startswith('nome,cognome,username,nome_produttore')
    assert 'Nome,Cognome,lisa,Produttore Test,Prodotto Test,,2,' in righe


def test_esporta_soci_senza_campagna(client):
    _crea_utente('mod', ruolo='moderatore')
    _login(client, 'mod')

    resp = client.get('/auth/esporta/soci', follow_redirects=True)

    assert resp.status_code == 200
    assert 'Nessuna campagna tesseramenti avviata' in resp.data.decode('utf8')
