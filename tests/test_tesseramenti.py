"""Test per la pagina /auth/tesseramenti.

Regressione: la pagina ha due form (Avvia Campagna con 'quota' e
Visualizza Tesserati con 'id'), ma la validazione richiedeva sempre
'quota': la sola visualizzazione dei tesserati di un anno falliva con
"Il campo 'quota' non può essere vuoto"."""

from tests.conftest import _connect, TEST_DB, get_csrf_token

URL = '/auth/tesseramenti'


def _campagna_con_tesserato(id_utente):
    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO tipologie_movimenti (id, nome)" " VALUES (3, 'tesseramento')"
        )
        cur.execute(
            "INSERT INTO campagne_tesseramenti (data_inizio, quota)"
            " VALUES (now() - interval '400 days', 8) RETURNING id"
        )
        id_campagna = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO movimenti (per_id_utente, tipologia, importo,
                                   descrizione, effettuato_il)
            VALUES (%s, 3, -8, 'Tesseramento annuale',
                    now() - interval '390 days')
            """,
            (id_utente,),
        )
    conn.close()
    return id_campagna


def test_visualizza_tesserati_senza_quota(login_moderatore, moderatore):
    client = login_moderatore
    id_campagna = _campagna_con_tesserato(moderatore['id'])

    resp = client.post(
        URL, data={'id': id_campagna, 'csrf_token': get_csrf_token(client, URL)}
    )

    html = resp.data.decode('utf8')
    assert resp.status_code == 200
    assert 'non può essere vuoto' not in html
    assert 'Utenti Tesserati (1)' in html


def test_visualizza_tesserati_senza_selezione(login_moderatore):
    client = login_moderatore
    resp = client.post(URL, data={'id': '', 'csrf_token': get_csrf_token(client, URL)})

    html = resp.data.decode('utf8')
    assert resp.status_code == 200
    assert 'Selezionare una campagna tesseramenti' in html


def test_visualizza_tesserati_campagna_inesistente(login_moderatore):
    client = login_moderatore
    resp = client.post(
        URL, data={'id': '999', 'csrf_token': get_csrf_token(client, URL)}
    )

    assert resp.status_code == 200
    assert 'Campagna tesseramenti inesistente' in resp.data.decode('utf8')


def test_avvia_campagna_richiede_quota(login_moderatore):
    client = login_moderatore
    resp = client.post(
        URL, data={'quota': '', 'csrf_token': get_csrf_token(client, URL)}
    )

    assert "Il campo &#39;quota&#39; non può essere vuoto" in resp.data.decode(
        'utf8'
    ) or "Il campo 'quota' non può essere vuoto" in resp.data.decode('utf8')
