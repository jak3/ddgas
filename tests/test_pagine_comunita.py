"""Test per le pagine Membri (/auth/list) e Accoglienza (/auth/accoglienza),
rifatte per la visualizzazione mobile, e per due errori emersi durante il
controllo di tutte le pagine a 375px:

- /stampa/storico/<id> andava in Errore 500 per un produttore senza
  ordini nello storico (IndexError su get_consegne()[0]);
- /stampa/dettagli_in_consegna mostrava "None" al posto del dettaglio
  quantità / specifica mancanti."""

from tests.conftest import _connect, TEST_DB
from tests.test_esporta_csv import _crea_utente, _login, _ordine_in_consegna_oggi


def _nuovo_iscritto(username, email, telefono):
    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO utenti (username, password, email, telefono, attivo,"
            " nome, cognome) VALUES (%s, 'x', %s, %s, false, 'Anna', 'Neri')"
            " RETURNING id",
            (username, email, telefono),
        )
        id_utente = cur.fetchone()[0]
        cur.execute("INSERT INTO nuovi_utenti (id_utente) VALUES (%s)", (id_utente,))
    conn.close()
    return id_utente


def test_accoglienza_riga_selezionabile_e_contatti(client):
    _crea_utente('mod', ruolo='moderatore')
    id_nuovo = _nuovo_iscritto('anna', 'anna@t.it', '333 1234567')
    _login(client, 'mod')

    html = client.get('/auth/accoglienza').data.decode('utf8')

    # la checkbox è dentro la <label> della riga: tap ovunque la seleziona
    assert '<label class="riga-utente">' in html
    assert 'name="checkbox" value="{0}"'.format(id_nuovo) in html
    assert 'href="mailto:anna@t.it"' in html
    assert 'href="tel:3331234567"' in html
    assert 'Attiva Selezionati' in html


def test_accoglienza_vuota(client):
    _crea_utente('mod', ruolo='moderatore')
    _login(client, 'mod')

    html = client.get('/auth/accoglienza').data.decode('utf8')

    assert 'Non ci sono nuovi iscritti da attivare.' in html
    assert 'Attiva Selezionati' not in html


def test_membri_inattivi_nascosti_e_link_permessi(client):
    id_mod = _crea_utente('mod', ruolo='moderatore')
    _nuovo_iscritto('anna', 'anna@t.it', '')
    _login(client, 'mod')

    html = client.get('/auth/list').data.decode('utf8')

    assert 'class="utente-inattivo display-none color-grey"' in html
    assert 'href="/auth/ruoli/{0}"'.format(id_mod) in html
    # niente id duplicati (prima ogni utente attivo aveva id="utiu")
    assert 'id="utiu"' not in html


def test_storico_produttore_senza_ordini(client, produttore_con_listino):
    _crea_utente('mod', ruolo='moderatore')
    _login(client, 'mod')

    resp = client.get('/stampa/storico/{0}'.format(produttore_con_listino))

    assert resp.status_code == 200
    assert 'Non ci sono ordini nello storico' in resp.data.decode('utf8')


def test_dettagli_in_consegna_senza_none(client, produttore_con_listino):
    id_mod = _crea_utente('mod', ruolo='moderatore')
    _ordine_in_consegna_oggi(produttore_con_listino, id_mod)
    _login(client, 'mod')

    html = client.get('/stampa/dettagli_in_consegna').data.decode('utf8')

    assert 'Prodotto Test' in html
    assert 'None' not in html


def test_tesseramenti_username_contenuto_in_un_altro(client):
    """Regressione: 'username not in utenti_tesserati|join' cercava una
    sottostringa, quindi "mo" (non tesserato, con saldo) spariva dagli
    utenti non tesserati se esisteva "mode" tesserato."""
    from tests.conftest import get_csrf_token

    id_mode = _crea_utente('mode', ruolo='moderatore')
    id_mo = _crea_utente('mo')
    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO tipologie_movimenti (id, nome)"
            " VALUES (1, 'versamento'), (3, 'giroconto')"
        )
        cur.execute(
            "INSERT INTO campagne_tesseramenti (data_inizio, quota)"
            " VALUES (now() - interval '10 days', 8) RETURNING id"
        )
        id_campagna = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO movimenti (per_id_utente, tipologia,"
            " importo, descrizione) VALUES"
            " (%s, 3, -8, 'Tesseramento 2026'), (%s, 1, 20, 'V')",
            (id_mode, id_mo),
        )
    conn.close()
    _login(client, 'mode')

    html = client.post(
        '/auth/tesseramenti',
        data={
            'id': id_campagna,
            'csrf_token': get_csrf_token(client, '/auth/tesseramenti'),
        },
    ).data.decode('utf8')

    non_tesserati = html.split('class="lista-utenti non-tesserati"')[1]
    assert '(mo)' in non_tesserati
    assert '(mode)' not in non_tesserati
