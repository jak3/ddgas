"""Test per la pagina Cassa (lista e creazione movimenti)."""

from werkzeug.security import generate_password_hash

from tests.conftest import TEST_DB, _connect, get_csrf_token


def _crea_utente_inattivo(username):
    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO utenti (username, password, email, attivo)"
            " VALUES (%s, %s, %s, false) RETURNING id",
            (username, generate_password_hash('pw'), '{0}@test.it'.format(username)),
        )
        id_utente = cur.fetchone()[0]
    conn.close()
    return id_utente


def test_list_movimenti_all_filtro_utente_non_richiede_importo(
    login_moderatore, moderatore
):
    """Regressione: il filtro "per utente" in Cassa POSTava id_utente
    attraverso check_inputs_movimento(), pensata per validare un intero
    form di inserimento movimento (importo/descrizione obbligatori),
    facendo fallire il filtro con "Il campo 'importo' non può essere
    vuoto" anche con un id utente perfettamente valido."""
    client = login_moderatore

    token = get_csrf_token(client, '/movimenti/list/all')
    resp = client.post(
        '/movimenti/list/all',
        data={'id_utente': moderatore['id'], 'csrf_token': token},
    )

    assert resp.status_code == 200, resp.data
    assert "non può essere vuoto".encode() not in resp.data


def test_list_movimenti_all_utenti_inattivi_in_fondo_e_marcati(
    login_moderatore, moderatore
):
    """Nel filtro utente di Cassa gli inattivi vanno mostrati (uno storico
    di cassa deve poter essere filtrato anche per un socio uscito), ma
    marcati e in fondo alla lista, non mescolati agli attivi."""
    id_inattivo = _crea_utente_inattivo('inattivotest')

    resp = login_moderatore.get('/movimenti/list/all')
    assert resp.status_code == 200, resp.data

    body = resp.data.decode('utf8')
    select = body[
        body.index('id="select-utente"') : body.index(
            '</select>', body.index('id="select-utente"')
        )
    ]

    assert 'class="inattivo"' in select
    pos_attivo = select.index('value="{0}"'.format(moderatore['id']))
    pos_inattivo = select.index('value="{0}" class="inattivo"'.format(id_inattivo))
    assert (
        pos_attivo < pos_inattivo
    ), "l'utente attivo deve precedere l'inattivo nel menu a tendina"


def test_girocontoa_esclude_utenti_inattivi(login_moderatore):
    """Creazione movimento (giroconto): un utente inattivo non deve essere
    selezionabile, per evitare accrediti/addebiti accidentali verso un
    account non più in uso."""
    id_inattivo = _crea_utente_inattivo('inattivotest2')

    resp = login_moderatore.get('/movimenti/girocontoa')
    assert resp.status_code == 200, resp.data
    assert 'value="{0}"'.format(id_inattivo).encode() not in resp.data


def test_versamento_in_cassa_chiude_la_dichiarazione_di_bonifico(
    login_moderatore, moderatore
):
    """Il tesoriere accredita i bonifici a mano in Cassa: un versamento
    per un utente con una dichiarazione pendente dello stesso importo deve
    chiudere la più vecchia (collegandola al movimento), così non resta
    'in attesa' nella pagina Ricarica con Bonifico né candidata per
    l'abbinamento di future righe dell'estratto conto. Importo diverso o
    altro utente: dichiarazione intatta."""
    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO tipologie_movimenti (id, nome) VALUES (1, 'versamento'),"
            " (2, 'prelievo'), (3, 'giroconto'), (5, 'rettifica')"
        )
        id_altro = _crea_utente_inattivo('altrodichiarante')
        dichiarazioni = [
            ('dich-vecchia', moderatore['id'], '150.00', '2026-10-01'),
            ('dich-nuova', moderatore['id'], '150.00', '2026-10-02'),
            ('dich-diversa', moderatore['id'], '80.00', '2026-10-01'),
            ('dich-altro', id_altro, '150.00', '2026-10-01'),
        ]
        for ref, id_u, importo, quando in dichiarazioni:
            cur.execute(
                "INSERT INTO ricariche_esterne"
                " (provider, provider_ref, id_utente, importo, creato_il)"
                " VALUES ('bonifico', %s, %s, %s, %s)",
                (ref, id_u, importo, quando),
            )
    conn.close()

    client = login_moderatore
    token = get_csrf_token(client, '/movimenti/')
    resp = client.post(
        '/movimenti/',
        data={
            'tipologia': '1',
            'importo': '150',
            'per_id_utente': moderatore['id'],
            'descrizione': 'Accredito sul conto',
            'effettuato_il': '',
            'csrf_token': token,
        },
    )
    assert resp.status_code == 200, resp.data
    assert 'avvenuta con successo' in resp.data.decode('utf8')

    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM movimenti WHERE per_id_utente = %s", (moderatore['id'],)
        )
        [(id_movimento,)] = cur.fetchall()
        cur.execute(
            "SELECT provider_ref, stato, id_movimento"
            " FROM ricariche_esterne ORDER BY provider_ref"
        )
        stati = {ref: (stato, id_m) for ref, stato, id_m in cur.fetchall()}
    conn.close()
    assert stati == {
        'dich-altro': ('creato', None),
        'dich-diversa': ('creato', None),
        'dich-nuova': ('creato', None),
        'dich-vecchia': ('completato', id_movimento),
    }
