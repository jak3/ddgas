"""Regressione: assegnare una referenza produttore o un ruolo falliva
sempre con un errore di validazione (es. "Id non conforme"), a causa di
una validazione che presumeva il form avesse un solo campo. Da quando è
stata aggiunta la protezione CSRF ogni form ne ha sempre almeno due
(csrf_token + il campo vero), e questi due punti non erano stati
aggiornati di conseguenza: uno prendeva "il primo valore del form" (di
fatto il csrf_token, inviato per primo nel markup), l'altro contava il
numero di campi per decidere quale validazione applicare. Bug preesistente
in produzione, segnalato da un utente reale che non riusciva ad assegnare
una referenza produttore."""

import psycopg2
from werkzeug.security import generate_password_hash

from tests.conftest import DB_HOST, TEST_DB, get_csrf_token


def _connect():
    conn = psycopg2.connect(dbname=TEST_DB, host=DB_HOST)
    conn.autocommit = True
    return conn


def test_produttori_update_assegna_referente(
    login_moderatore, moderatore, produttore_con_listino
):
    """La select 'id_utente' della pagina produttore, validata prendendo
    list(request.form.values())[0]: con il csrf_token sempre inviato per
    primo, veniva validato quello al posto dell'id scelto, fallendo
    sempre con 'Id non conforme'."""
    conn = _connect()
    with conn.cursor() as cur:
        # _create_referente() ha l'id del ruolo 'referente' hardcoded a 2
        # (limite preesistente, non oggetto di questo fix): il ruolo
        # 'moderatore' della fixture `moderatore` è il primo inserito
        # (id=1), quindi 'referente' come secondo diventa id=2.
        cur.execute("INSERT INTO ruoli (nome, descrizione) VALUES ('referente', '')")
    conn.close()

    client = login_moderatore
    id_produttore = produttore_con_listino
    token = get_csrf_token(client, '/produttori/{0}/update'.format(id_produttore))

    # Ordine dei campi rilevante: nel form reale csrf_field() viene
    # renderizzato PRIMA della select id_utente (produttori/update.html),
    # lo stesso ordine con cui Werkzeug serializza questo dict.
    resp = client.post(
        '/produttori/{0}/update'.format(id_produttore),
        data={'csrf_token': token, 'id_utente': str(moderatore['id'])},
    )
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            'SELECT 1 FROM referenze' ' WHERE id_produttore = %s AND id_utente = %s',
            (id_produttore, moderatore['id']),
        )
        assert cur.fetchone() is not None, 'la referenza non è stata creata'
    conn.close()


def test_gestione_permessi_assegna_ruolo(login_moderatore, moderatore):
    """Stesso bug, versione 'Gestione Permessi': la scelta tra validare
    un id_ruolo/id_produttore o l'intero profilo si basava sul NUMERO di
    campi del form (>1 = form profilo). Con il csrf_token sempre presente,
    anche il form 'assegna ruolo' (un solo select) arrivava a due campi,
    finendo validato come un aggiornamento profilo e fallendo sempre (es.
    'Username non conforme o non inserito')."""
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO ruoli (nome, descrizione) VALUES ('presidi', '')"
            " RETURNING id"
        )
        id_ruolo = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO utenti (username, password, email, attivo)"
            " VALUES (%s, %s, %s, true) RETURNING id",
            ('gasista_c', generate_password_hash('pw'), 'gasista_c@test.it'),
        )
        id_utente_target = cur.fetchone()[0]
    conn.close()

    client = login_moderatore
    token = get_csrf_token(client, '/auth/ruoli/{0}'.format(id_utente_target))

    resp = client.post(
        '/auth/ruoli/{0}'.format(id_utente_target),
        data={'id_ruolo': str(id_ruolo), 'csrf_token': token},
    )
    assert resp.status_code == 200, resp.data
    assert b'Sono stati riscontrati errori' not in resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            'SELECT 1 FROM arruolati WHERE id_ruolo = %s AND id_utente = %s',
            (id_ruolo, id_utente_target),
        )
        assert cur.fetchone() is not None, 'il ruolo non è stato associato'
    conn.close()
