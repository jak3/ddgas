""" Test per la classificazione degli ordini tra "Le Tue Prossime
Consegne" e "In Fase di Rettifica" nella pagina /ordini/.

Regressione per un bug segnalato da un gasista: il giorno stesso della
consegna (latte, consegnato al mattino), guardando la pagina la sera il
produttore risultava già sotto "In Fase di Rettifica" invece che "Le Tue
Prossime Consegne". Causa: create()/update() assegnano sempre le 19:00 al
campo 'consegna', a prescindere dall'orario reale della consegna, e
list_ordini() confrontava l'orario esatto (consegna < adesso()) invece
del solo giorno di calendario.

Più il salvataggio dell'ordine (effettua_ordine) e la sua interazione
con l'allocazione dei pacchi (rimuovi_pacchi_inconclusi): chi risalva il
form non deve perdere la priorità su un pacco già richiesto. """

from datetime import timedelta

import psycopg2
from werkzeug.security import generate_password_hash

from delek.controller.support_func_ordini import (
    _delete, rimuovi_pacchi_inconclusi)
from delek.controller.tempo import adesso
from tests.conftest import TEST_DB, get_csrf_token, messaggi_inviati


def _connect():
    conn = psycopg2.connect(dbname=TEST_DB, host='127.0.0.1')
    conn.autocommit = True
    return conn


def _crea_utente(cur, username):
    cur.execute(
        "INSERT INTO utenti (username, password, email, attivo)"
        " VALUES (%s, %s, %s, true) RETURNING id",
        (username, generate_password_hash('pw'),
         '{0}@test.it'.format(username)),
    )
    return cur.fetchone()[0]


def _login(app, username, password='pw'):
    client = app.test_client()
    token = get_csrf_token(client, '/auth/login')
    resp = client.post('/auth/login', data={
        'username': username, 'password': password, 'csrf_token': token,
    })
    assert resp.status_code == 302, resp.data
    return client


def _dai_credito(cur, id_utente, importo):
    cur.execute(
        "INSERT INTO tipologie_movimenti (id, nome) VALUES (1, 'versamento')"
        " ON CONFLICT DO NOTHING"
    )
    cur.execute(
        "INSERT INTO movimenti (per_id_utente, tipologia, importo, descrizione)"
        " VALUES (%s, 1, %s, 'credito test')",
        (id_utente, importo),
    )


def _apri_ordine(cur, id_produttore, giorni=7):
    cur.execute(
        "INSERT INTO dettagli_ordini (id_produttore, scadenza, consegna)"
        " VALUES (%s, %s, %s)",
        (id_produttore, adesso() + timedelta(days=giorni),
         adesso() + timedelta(days=giorni + 5)),
    )


def _listino_pasta_e_altro(cur, id_produttore):
    """ Converte l'unico prodotto della fixture produttore_con_listino in
    un prodotto "a pacchi" (Pasta, n_min_colli=12) e ne aggiunge un
    secondo (Zzz Altro, n_min_colli=1). Stessa categoria ('') per
    entrambi: get_prodotti() li ordina per descrizione_prodotto, quindi
    sempre [Pasta, Zzz Altro] — l'ordine atteso dal form. """
    cur.execute(
        "UPDATE listino_{0} SET descrizione_prodotto = 'Pasta',"
        " n_min_colli = 12, prezzo = 1.00".format(id_produttore)
    )
    cur.execute("SELECT id FROM listino_{0}".format(id_produttore))
    id_pasta = cur.fetchone()[0]
    cur.execute(
        "INSERT INTO listino_{0}"
        " (descrizione_prodotto, prezzo, n_min_colli) VALUES"
        " ('Zzz Altro', 1.00, 1) RETURNING id".format(id_produttore)
    )
    id_altro = cur.fetchone()[0]
    return id_pasta, id_altro


def _submit_ordine(client, id_produttore, id_pasta, id_altro,
                   colli_pasta, colli_altro):
    token = get_csrf_token(
        client, '/ordini/effettua/{0}'.format(id_produttore))
    return client.post(
        '/ordini/effettua/{0}'.format(id_produttore),
        data={
            'id_prodotto': [str(id_pasta), str(id_altro)],
            'prezzo': ['1.00', '1.00'],
            'colli_richiesti': [str(colli_pasta), str(colli_altro)],
            'specifica': ['', ''],
            'csrf_token': token,
        },
    )


def _colli(id_produttore, id_prodotto, id_utente):
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            'SELECT colli_richiesti FROM ordine_in_corso_{0}'
            ' WHERE id_prodotto = %s AND id_utente = %s'.format(
                id_produttore), (id_prodotto, id_utente))
        row = cur.fetchone()
    conn.close()
    return row[0] if row else 0


def test_pacco_priorita_preservata_dopo_risalvataggio_form(
    app, login_moderatore, moderatore, produttore_con_listino
):
    """ A ordina un prodotto a pacchi per primo, B lo ordina dopo, poi A
    riapre il form e lo risalva toccando un prodotto diverso (Pasta
    invariata). Deve essere B, arrivato dopo, a perdere l'eccedenza
    quando il pacco non torna esatto — non A. """
    id_produttore = produttore_con_listino
    conn = _connect()
    with conn.cursor() as cur:
        id_pasta, id_altro = _listino_pasta_e_altro(cur, id_produttore)
        _apri_ordine(cur, id_produttore)
        _dai_credito(cur, moderatore['id'], 100)
        id_b = _crea_utente(cur, 'gasista_b')
        _dai_credito(cur, id_b, 100)
    conn.close()

    client_a = login_moderatore

    # A, per primo: 6/12 di Pasta
    resp = _submit_ordine(client_a, id_produttore, id_pasta, id_altro, 6, 0)
    assert resp.status_code == 200, resp.data

    # B, dopo A: 9/12 di Pasta -> totale 15, eccedenza 3 sul pacco da 12
    client_b = _login(app, 'gasista_b')
    resp = _submit_ordine(client_b, id_produttore, id_pasta, id_altro, 9, 0)
    assert resp.status_code == 200, resp.data

    # A riapre il form e lo risalva: Pasta invariata (6), aggiunge Altro
    resp = _submit_ordine(client_a, id_produttore, id_pasta, id_altro, 6, 2)
    assert resp.status_code == 200, resp.data

    with app.app_context():
        rimuovi_pacchi_inconclusi([{'id_produttore': id_produttore}])

    assert _colli(id_produttore, id_pasta, moderatore['id']) == 6, (
        "A ha ordinato la pasta per primo: non deve perdere l'eccedenza")
    assert _colli(id_produttore, id_pasta, id_b) == 6, (
        "B ha ordinato dopo A: deve perdere l'eccedenza (9 -> 6)")


def test_submit_ripetuto_valori_identici_non_duplica_ne_cambia_timestamp(
    login_moderatore, moderatore, produttore_con_listino
):
    """ Un secondo submit con gli stessi valori aggiorna la riga esistente
    (UPDATE), non ne crea una seconda, e non tocca effettuato_il. """
    id_produttore = produttore_con_listino
    conn = _connect()
    with conn.cursor() as cur:
        id_pasta, id_altro = _listino_pasta_e_altro(cur, id_produttore)
        _apri_ordine(cur, id_produttore)
        _dai_credito(cur, moderatore['id'], 100)
    conn.close()

    client = login_moderatore
    resp = _submit_ordine(client, id_produttore, id_pasta, id_altro, 6, 0)
    assert resp.status_code == 200, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            'SELECT id, effettuato_il FROM ordine_in_corso_{0}'
            ' WHERE id_prodotto = %s AND id_utente = %s'.format(
                id_produttore), (id_pasta, moderatore['id']))
        id_riga_1, effettuato_il_1 = cur.fetchone()
    conn.close()

    resp = _submit_ordine(client, id_produttore, id_pasta, id_altro, 6, 0)
    assert resp.status_code == 200, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            'SELECT id, effettuato_il FROM ordine_in_corso_{0}'
            ' WHERE id_prodotto = %s AND id_utente = %s'.format(
                id_produttore), (id_pasta, moderatore['id']))
        righe = cur.fetchall()
    conn.close()

    assert len(righe) == 1, "il submit ripetuto non deve duplicare la riga"
    assert righe[0][0] == id_riga_1, "deve essere la stessa riga (UPDATE)"
    assert righe[0][1] == effettuato_il_1, "effettuato_il non deve cambiare"


def test_capping_colli_disponibili_e_messaggio_flash(
    app, login_moderatore, moderatore, produttore_con_listino
):
    """ Se la richiesta supera colli_disponibili al netto di quanto già
    ordinato da altri, viene accreditato solo il massimo possibile e
    compare il messaggio "al posto di ... per disponibilità massima
    raggiunta" — comportamento invariato rispetto a prima del fix. """
    id_produttore = produttore_con_listino
    conn = _connect()
    with conn.cursor() as cur:
        id_pasta, id_altro = _listino_pasta_e_altro(cur, id_produttore)
        cur.execute(
            'UPDATE listino_{0} SET colli_disponibili = 5 WHERE id = %s'
            .format(id_produttore), (id_altro,))
        _apri_ordine(cur, id_produttore)
        _dai_credito(cur, moderatore['id'], 100)
        id_b = _crea_utente(cur, 'gasista_b')
        _dai_credito(cur, id_b, 100)
    conn.close()

    client_b = _login(app, 'gasista_b')
    resp = _submit_ordine(client_b, id_produttore, id_pasta, id_altro, 0, 3)
    assert resp.status_code == 200, resp.data

    client_a = login_moderatore
    resp = _submit_ordine(client_a, id_produttore, id_pasta, id_altro, 0, 4)
    assert resp.status_code == 200, resp.data
    assert 'al posto di 4 per disponibilità massima raggiunta'.encode() \
        in resp.data

    assert _colli(id_produttore, id_altro, moderatore['id']) == 2, (
        "5 disponibili - 3 già ordinati da B = 2 residui per A")


def test_prodotto_non_riconfermato_viene_rimosso(
    login_moderatore, moderatore, produttore_con_listino
):
    """ Un prodotto rimesso a 0 colli in un submit successivo sparisce
    dall'ordine; gli altri prodotti restano invariati. """
    id_produttore = produttore_con_listino
    conn = _connect()
    with conn.cursor() as cur:
        id_pasta, id_altro = _listino_pasta_e_altro(cur, id_produttore)
        _apri_ordine(cur, id_produttore)
        _dai_credito(cur, moderatore['id'], 100)
    conn.close()

    client = login_moderatore
    resp = _submit_ordine(client, id_produttore, id_pasta, id_altro, 6, 2)
    assert resp.status_code == 200, resp.data
    assert _colli(id_produttore, id_pasta, moderatore['id']) == 6
    assert _colli(id_produttore, id_altro, moderatore['id']) == 2

    resp = _submit_ordine(client, id_produttore, id_pasta, id_altro, 0, 2)
    assert resp.status_code == 200, resp.data
    assert _colli(id_produttore, id_pasta, moderatore['id']) == 0
    assert _colli(id_produttore, id_altro, moderatore['id']) == 2


def test_consegna_oggi_resta_tra_le_prossime_consegne(
    login_moderatore, moderatore, produttore_con_listino
):
    """ Guardando la pagina la sera dello stesso giorno della consegna
    (dopo le 19:00 fissate internamente su 'consegna'), l'ordine deve
    restare sotto "Le Tue Prossime Consegne", non apparire già come "In
    Fase di Rettifica": il confronto va fatto sul giorno di calendario,
    non sull'orario esatto. """
    id_produttore = produttore_con_listino
    conn = _connect()
    with conn.cursor() as cur:
        # @sollecito su list_ordini() reindirizza a /auth/info se mancano
        # nome/cognome/cf: la fixture moderatore non li imposta.
        cur.execute(
            "UPDATE utenti SET nome = 'Test', cognome = 'Test',"
            " cf = 'TSTTST00A00A000A' WHERE id = %s", (moderatore['id'],))
        cur.execute(
            'SELECT id FROM listino_{0} LIMIT 1'.format(id_produttore))
        id_prodotto = cur.fetchone()[0]
        # scadenza passata, consegna oggi ma a un orario già passato
        # rispetto ad "adesso" (simula di guardare la pagina a sera)
        cur.execute(
            "INSERT INTO dettagli_ordini (id_produttore, scadenza, consegna)"
            " VALUES (%s, %s, %s)",
            (id_produttore, adesso() - timedelta(hours=1),
             adesso() - timedelta(minutes=1)),
        )
        cur.execute(
            'INSERT INTO ordine_in_corso_{0}'
            ' (id_utente, id_prodotto, colli_richiesti) VALUES (%s, %s, 1)'
            .format(id_produttore),
            (moderatore['id'], id_prodotto),
        )
    conn.close()

    resp = login_moderatore.get('/ordini/')
    assert resp.status_code == 200, resp.data
    assert '/ordini/update/{0}'.format(id_produttore).encode() in resp.data, (
        "l'ordine dovrebbe comparire tra 'Le Tue Prossime Consegne'"
        " (bottone Modifica) lo stesso giorno della consegna")
    assert ('/ordini/rettifica/{0}'.format(id_produttore).encode()
            not in resp.data), (
        "l'ordine non dovrebbe ancora comparire in 'In Fase di Rettifica'"
        " lo stesso giorno della consegna")


def test_consegna_ieri_passa_in_fase_di_rettifica(
    login_moderatore, moderatore, produttore_con_listino
):
    """ Non-regressione: dal giorno successivo alla consegna, l'ordine
    deve comunque passare in "In Fase di Rettifica". """
    id_produttore = produttore_con_listino
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE utenti SET nome = 'Test', cognome = 'Test',"
            " cf = 'TSTTST00A00A000A' WHERE id = %s", (moderatore['id'],))
        cur.execute(
            'SELECT id FROM listino_{0} LIMIT 1'.format(id_produttore))
        id_prodotto = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO dettagli_ordini (id_produttore, scadenza, consegna)"
            " VALUES (%s, %s, %s)",
            (id_produttore, adesso() - timedelta(days=2),
             adesso() - timedelta(days=1)),
        )
        cur.execute(
            'INSERT INTO ordine_in_corso_{0}'
            ' (id_utente, id_prodotto, colli_richiesti) VALUES (%s, %s, 1)'
            .format(id_produttore),
            (moderatore['id'], id_prodotto),
        )
    conn.close()

    resp = login_moderatore.get('/ordini/')
    assert resp.status_code == 200, resp.data
    assert ('/ordini/rettifica/{0}'.format(id_produttore).encode()
            in resp.data), (
        "l'ordine dovrebbe comparire in 'In Fase di Rettifica' il giorno"
        " dopo la consegna")


def _post_create_ordine(client, id_produttore, **extra):
    token = get_csrf_token(client, '/ordini/create')
    data = {
        'id_produttore': id_produttore,
        'scadenza': (adesso() + timedelta(days=3)).strftime('%Y-%m-%d'),
        'consegna': (adesso() + timedelta(days=7)).strftime('%Y-%m-%d'),
        'minimo_ordine': '',
        'csrf_token': token,
    }
    data.update(extra)
    return client.post('/ordini/create', data=data)


def test_apertura_ordine_invia_una_email_alla_mailing_list(
    smtp, app, login_moderatore, produttore_con_listino
):
    """ Aprire un nuovo ordine deve inviare UNA sola email all'indirizzo
    impostato in config/associazione.yaml (regole.
    mailing_list_apertura_ordini), non una per ogni gasista iscritto. """
    app.config['ASSOCIAZIONE']['regole']['mailing_list_apertura_ordini'] = (
        'dai-gas@googlegroups.com')

    resp = _post_create_ordine(login_moderatore, produttore_con_listino,
                               nota='Portare sacchetti')
    assert resp.status_code == 302, resp.data

    [msg] = messaggi_inviati(smtp)
    assert msg['To'] == 'dai-gas@googlegroups.com'
    assert 'Produttore Test' in msg['Subject']
    corpo = msg.get_content()
    assert 'Produttore Test' in corpo
    assert 'Portare sacchetti' in corpo
    assert '/ordini/effettua/{0}'.format(produttore_con_listino) in corpo


def test_apertura_ordine_creato_anche_se_invio_email_fallisce(
    smtp, app, login_moderatore, produttore_con_listino
):
    """ Un fallimento dell'invio della notifica non deve mai impedire la
    creazione dell'ordine, già avvenuta nello stesso INSERT. """
    app.config['ASSOCIAZIONE']['regole']['mailing_list_apertura_ordini'] = (
        'dai-gas@googlegroups.com')
    smtp.send_message.side_effect = Exception('boom')

    resp = _post_create_ordine(login_moderatore, produttore_con_listino)
    assert resp.status_code == 302, resp.data

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            'SELECT id FROM dettagli_ordini WHERE id_produttore = %s',
            (produttore_con_listino,))
        assert cur.fetchone() is not None, (
            "l'ordine deve essere creato anche se l'invio della notifica"
            " fallisce")
    conn.close()


def test_apertura_ordine_senza_mailing_list_configurata_non_invia(
    smtp, app, login_moderatore, produttore_con_listino
):
    """ Senza regole.mailing_list_apertura_ordini configurata (default
    per una nuova installazione), la notifica viene saltata
    silenziosamente e l'ordine si crea comunque. """
    app.config['ASSOCIAZIONE']['regole']['mailing_list_apertura_ordini'] = None

    resp = _post_create_ordine(login_moderatore, produttore_con_listino)
    assert resp.status_code == 302, resp.data
    assert smtp.send_message.call_count == 0

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            'SELECT id FROM dettagli_ordini WHERE id_produttore = %s',
            (produttore_con_listino,))
        assert cur.fetchone() is not None
    conn.close()


# --- Pacchi: priorità per ordine d'arrivo del singolo pezzo ---------------

def _prepara_pacchi(cur, id_produttore, id_a):
    """ Pasta a pacchi da 12, ordine aperto, credito per A e per un
    secondo gasista B (creato qui). Ritorna (id_pasta, id_altro, id_b). """
    id_pasta, id_altro = _listino_pasta_e_altro(cur, id_produttore)
    _apri_ordine(cur, id_produttore)
    _dai_credito(cur, id_a, 100)
    id_b = _crea_utente(cur, 'gasista_b')
    _dai_credito(cur, id_b, 100)
    return id_pasta, id_altro, id_b


def _taglia(app, id_produttore):
    with app.app_context():
        rimuovi_pacchi_inconclusi([{'id_produttore': id_produttore}])


def _tranche(id_produttore):
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(
            'SELECT id_utente, id_prodotto, colli FROM tranche_ordini'
            ' WHERE id_produttore = %s ORDER BY richiesto_il, id',
            (id_produttore,))
        righe = cur.fetchall()
    conn.close()
    return righe


def test_pezzi_aggiunti_dopo_valgono_da_quando_sono_aggiunti(
    app, login_moderatore, moderatore, produttore_con_listino
):
    """ Lo scenario segnalato: A chiede 6 pezzi, poi B ne chiede 6, poi A
    sale a 12. Totale 18 su pacchi da 12: eccedenza 6. Prima venivano
    tagliati i 6 di B, perché la riga di A conservava la data della sua
    prima richiesta anche per i pezzi aggiunti dopo. Ora l'eccedenza sono
    i 6 pezzi aggiunti da A dopo B; A non perde però il posto dei primi 6. """
    id_produttore = produttore_con_listino
    conn = _connect()
    with conn.cursor() as cur:
        id_pasta, id_altro, id_b = _prepara_pacchi(
            cur, id_produttore, moderatore['id'])
    conn.close()
    client_a = login_moderatore
    client_b = _login(app, 'gasista_b')

    _submit_ordine(client_a, id_produttore, id_pasta, id_altro, 6, 0)
    _submit_ordine(client_b, id_produttore, id_pasta, id_altro, 6, 0)
    _submit_ordine(client_a, id_produttore, id_pasta, id_altro, 12, 0)

    # Riepilogo personale prima della scadenza: A vede i SUOI 6 pezzi
    # scoperti, B vede il suo ordine confermato (non il resto di tutti).
    pagina = '/ordini/effettua/{0}'.format(id_produttore)
    html_a = client_a.get(pagina).data.decode('utf8')
    html_b = client_b.get(pagina).data.decode('utf8')
    assert '6 dei tuoi pezzi non fanno ancora parte' in html_a
    assert 'Ordine Confermato!' in html_b
    assert 'dei tuoi pezzi' not in html_b

    _taglia(app, id_produttore)
    assert _colli(id_produttore, id_pasta, moderatore['id']) == 6
    assert _colli(id_produttore, id_pasta, id_b) == 6

    # Idempotente: un secondo passaggio (la pagina ordini lo invoca ad
    # ogni visita) non taglia altro.
    _taglia(app, id_produttore)
    assert _colli(id_produttore, id_pasta, moderatore['id']) == 6
    assert _colli(id_produttore, id_pasta, id_b) == 6
    assert sum(colli for _, _, colli in _tranche(id_produttore)) == 12


def test_ridurre_toglie_i_pezzi_chiesti_per_ultimi(
    app, login_moderatore, moderatore, produttore_con_listino
):
    """ A chiede 8, B chiede 6 (totale 14, eccedenza 2 di B). A scende a 4
    e poi risale a 8: i 4 riaggiunti valgono da adesso, quindi ora
    l'eccedenza sono 2 dei pezzi riaggiunti da A, non quelli di B. """
    id_produttore = produttore_con_listino
    conn = _connect()
    with conn.cursor() as cur:
        id_pasta, id_altro, id_b = _prepara_pacchi(
            cur, id_produttore, moderatore['id'])
    conn.close()
    client_a = login_moderatore
    client_b = _login(app, 'gasista_b')

    _submit_ordine(client_a, id_produttore, id_pasta, id_altro, 8, 0)
    _submit_ordine(client_b, id_produttore, id_pasta, id_altro, 6, 0)
    _submit_ordine(client_a, id_produttore, id_pasta, id_altro, 4, 0)
    _submit_ordine(client_a, id_produttore, id_pasta, id_altro, 8, 0)

    id_a = moderatore['id']
    assert _tranche(id_produttore) == [
        (id_a, id_pasta, 4), (id_b, id_pasta, 6), (id_a, id_pasta, 4)]

    _taglia(app, id_produttore)
    assert _colli(id_produttore, id_pasta, id_a) == 6
    assert _colli(id_produttore, id_pasta, id_b) == 6


def test_ordini_aperti_prima_delle_tranche_usano_effettuato_il(
    app, login_moderatore, moderatore, produttore_con_listino
):
    """ Righe già presenti al deploy, senza tranche: valgono come richieste
    alla data effettuato_il della riga. Se poi A aggiunge pezzi dal form,
    solo quelli valgono da adesso. """
    id_produttore = produttore_con_listino
    id_a = moderatore['id']
    conn = _connect()
    with conn.cursor() as cur:
        id_pasta, id_altro, id_b = _prepara_pacchi(cur, id_produttore, id_a)
        for id_utente, colli, giorni_fa in ((id_a, 6, 2), (id_b, 6, 1)):
            cur.execute(
                'INSERT INTO ordine_in_corso_{0}'
                ' (id_utente, id_prodotto, colli_richiesti, effettuato_il)'
                ' VALUES (%s, %s, %s, %s)'.format(id_produttore),
                (id_utente, id_pasta, colli,
                 adesso() - timedelta(days=giorni_fa)))
    conn.close()

    # A (riga di 2 giorni fa) sale da 6 a 10: i 4 nuovi pezzi sono gli
    # ultimi arrivati, dopo i 6 di B di ieri. Totale 16, eccedenza 4.
    _submit_ordine(login_moderatore, id_produttore, id_pasta, id_altro, 10, 0)

    _taglia(app, id_produttore)
    assert _colli(id_produttore, id_pasta, id_a) == 6
    assert _colli(id_produttore, id_pasta, id_b) == 6


def test_rimozione_ordine_e_chiusura_puliscono_le_tranche(
    app, login_moderatore, moderatore, produttore_con_listino
):
    """ rimuovi_singolo_ordine (rettifica) toglie le tranche di
    quell'utente, _delete (chiusura/annullamento) tutte quelle del
    produttore: non devono restare a falsare l'ordine successivo. """
    id_produttore = produttore_con_listino
    conn = _connect()
    with conn.cursor() as cur:
        id_pasta, id_altro, id_b = _prepara_pacchi(
            cur, id_produttore, moderatore['id'])
    conn.close()
    client_a = login_moderatore
    _submit_ordine(client_a, id_produttore, id_pasta, id_altro, 6, 0)
    _submit_ordine(_login(app, 'gasista_b'), id_produttore, id_pasta,
                   id_altro, 6, 0)

    token = get_csrf_token(
        client_a, '/ordini/effettua/{0}'.format(id_produttore))
    resp = client_a.post(
        '/ordini/rettifica/{0}/rimuovi/{1}'.format(id_produttore, id_b),
        data={'csrf_token': token})
    assert resp.status_code == 302, resp.data
    assert _tranche(id_produttore) == [(moderatore['id'], id_pasta, 6)]

    with app.app_context():
        _delete(id_produttore)
    assert _tranche(id_produttore) == []
