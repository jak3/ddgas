"""Support functions to controller/ordini"""

import json
from collections import defaultdict
from functools import wraps

from flask import current_app, flash, g, redirect, url_for

from delek.controller.auth import get_utente_by_id

from delek.controller.db import atomic, get_db
from delek.controller.db_wrapper import (
    get_spesa_totale_utenti,
    get_totale_utente_temporaneo,
)

from delek.controller.listini import get_prodotti
from delek.controller.presidi import get_presidi
from delek.controller.tempo import adesso


def get_ordini_in_corso(id_produttore):
    """Ritorna le righe corrispondenti alla tabella con gli ordini in corso
    per il produttore id_produttore"""

    get_db().execute(
        """
        SELECT {column_names} FROM ordine_in_corso_{idp}
        """.format(
            column_names=', '.join(
                ['id_utente', 'id_prodotto', 'colli_richiesti', 'specifica']
            ),
            idp=id_produttore,
        )
    )

    return get_db().fetchall()


def get_prodotti_ordinati_da_tutti(id_produttore, id_utente=None):
    """Ritorna tutti i prodotti ordinati da tutti i gasisti"""

    ordini = get_ordini_in_corso(id_produttore)

    # { 1: {'colli_richiesti': 2, 'specifica': None},
    #   5: {'colli_richiesti': 1, 'specifica': None} }
    def filtroif(x, y):
        return x == y if y else True

    ordini = {
        idp: dict(zip(['colli_richiesti', 'specifica'], [colli, spec]))
        for [idu, idp, colli, spec] in ordini
        if filtroif(idu, id_utente)
    }

    prodotti = []
    pacchi = dict(get_colli_totali_pacchi(id_produttore))
    for prodotto in get_prodotti(id_produttore, disponibile=True):
        tdp = dict(prodotto)
        tdp.update(
            {
                'colli_rimasti': (
                    tdp['colli_disponibili']
                    - _get_totale_ordinati(id_produttore, tdp['id'])
                    if tdp['colli_disponibili'] != 0
                    else -1
                )
            }
        )
        if tdp['id'] in ordini.keys():
            tdp.update(ordini[tdp['id']])
            tdp.update(
                {'prezzo_totale': ordini[tdp['id']]['colli_richiesti'] * tdp['prezzo']}
            )
        if tdp['id'] in pacchi.keys():
            tdp.update({'totale_ordinati': pacchi[tdp['id']]})
        prodotti.append(tdp)

    return prodotti


def get_prodotti_ordinati(id_produttore, id_utente=None):
    """Ritorna tutti i prodotti ordinati da id_produttore, ordinati per
    username, categoria, descrizione_prodotto
    """
    prodotti_ordinati = list(
        filter(
            lambda p: 'colli_richiesti' in p.keys(),
            get_prodotti_ordinati_da_tutti(id_produttore, id_utente),
        )
    )
    _aggiungi_dettaglio_pacchi_inconclusi(id_produttore, prodotti_ordinati)

    return prodotti_ordinati


def _aggiungi_dettaglio_pacchi_inconclusi(id_produttore, prodotti_ordinati):
    """Per ogni prodotto a pacchi aggiunge 'pending': quanti dei pezzi
    dell'utente in sessione (non di tutti) resterebbero fuori da un pacco
    chiuso se l'ordine scadesse adesso. Stesso calcolo usato alla scadenza
    da rimuovi_pacchi_inconclusi(), così il riepilogo mostra esattamente
    cosa succederà se nessuno cambia più l'ordine."""
    tagli = calcola_tagli(id_produttore)
    for prodotto in prodotti_ordinati:
        if prodotto['n_min_colli'] > 1:
            prodotto['pending'] = tagli.get((prodotto['id'], g.user['id']), 0)


def _get_archivio_ordini(limit=None):
    # Non presenti in tabella dettagli_ordini, ma solo se si tratta di
    # acquisti, ovvero con tipologia = 4 (vedi tabella tipologie_movimenti)
    query = """
        SELECT storico_ordini.id as id_storico,
                consegna, importo, nome, prodotto_principale
        FROM storico_ordini INNER JOIN produttori
                    ON produttori.id = id_produttore
        WHERE id_utente = %s
        ORDER BY consegna DESC
        """
    if limit:
        query += 'LIMIT ' + str(limit)

    get_db().execute(query, [g.user['id']])

    return get_db().fetchall()


def _get_totale_ordinati(id_produttore, id_prodotto, notmine=False):
    query = """
            SELECT SUM(colli_richiesti) as totale_ordinati
            FROM ordine_in_corso_{0}
            WHERE id_prodotto = %s
            """.format(id_produttore)

    if notmine:
        query += 'AND id_utente != {0}'.format(g.user['id'])

    get_db().execute(query, (id_prodotto,))
    totale = get_db().fetchone()['totale_ordinati']
    return totale if totale else 0


def _check_inputs_vincoli(id_produttore, inputs):
    # Credito sufficente
    dbi = get_db()

    # Utenza Attiva
    dbi.execute(
        'SELECT id FROM utenti WHERE id = %s AND attivo = TRUE', (g.user['id'],)
    )

    if dbi.rowcount < 1:
        return {
            'error_msg': 'Spiacente, non risulti un utente attivo.'
            ' Tesseramento effettuato correttamente?'
        }

    # dal totale temporaneo tolgo l'ordine vecchio se presente del produttore
    # in questione
    dbi.execute(
        """
            SELECT SUM(prezzo*colli_richiesti) as totale
            FROM ordine_in_corso_{0} INNER JOIN listino_{0}
                ON listino_{0}.id = id_prodotto
            WHERE id_utente = %s
        """.format(id_produttore),
        (g.user['id'],),
    )
    in_corso = dbi.fetchone()
    in_corso = float(in_corso['totale']) if in_corso['totale'] else 0
    colli_richiesti = [int(cr) if cr else 0 for cr in inputs.getlist('colli_richiesti')]

    if (get_totale_utente_temporaneo() + in_corso) < sum(
        [
            float(p) * float(cr)
            for p, cr in zip(inputs.getlist('prezzo'), colli_richiesti)
        ]
    ):
        return {
            'error_msg': 'Credito insufficente per coprire tutti gli ordini.'
            ' Vai alla voce Ricarica per accreditare con carta.'
        }

    for i, prodotto in enumerate(get_prodotti(id_produttore, disponibile=True)):
        # Superamento n_max_colli
        if (
            prodotto['n_max_colli'] != 0
            and colli_richiesti[i] > prodotto['n_max_colli']
        ):
            return {
                'error_msg': ' '.join(
                    [
                        'Colli Massimi per Gasista:',
                        str(prodotto['n_max_colli']),
                        'ne hai ordinati',
                        str(colli_richiesti[i]),
                    ]
                )
            }

        # Superamento colli_disponibili (singolo utente)
        if (
            prodotto['colli_disponibili'] != 0
            and colli_richiesti[i] > prodotto['colli_disponibili']
        ):
            return {
                'error_msg': ' '.join(
                    [
                        'Il numero di colli ordinati di',
                        prodotto['descrizione_prodotto'],
                        '(',
                        colli_richiesti[i],
                        ') eccede la disponibilità',
                        'del produttore (',
                        str(prodotto['colli_disponibili']),
                        ')',
                    ]
                )
            }

        # Superamento colli_disponibili (tutti gli utenti)
        ordinati = _get_totale_ordinati(id_produttore, prodotto['id'])
        if (
            prodotto['colli_disponibili'] > 0
            and ordinati > prodotto['colli_disponibili']
        ):
            return {
                'error_msg': 'Esaurita disponibilità per '
                + prodotto['descrizione_prodotto']
            }

    return {}


def _inserisci_rettifica(id_utente, id_produttore, importo, motivazione, consegna):
    """Inserisce la rettifica nei movimenti e nello storico"""
    dbi = get_db()
    id_utente = int(id_utente)

    dbi.execute("SELECT nome FROM produttori WHERE id = %s", (id_produttore,))
    nome_produttore = dbi.fetchone()['nome']

    dbi.execute("""
        SELECT id_utente,
               json_agg(json_build_array(colli_richiesti,
               descrizione_prodotto, dettaglio_qta, prezzo)) AS dettaglio
        FROM ordine_in_corso_{0} INNER JOIN listino_{0} ON
             ordine_in_corso_{0}.id_prodotto = listino_{0}.id
        GROUP BY id_utente
        """.format(id_produttore))
    dettagli_prodotti = dict(dbi.fetchall())

    motivazione = (
        ' '.join(['Acquisto', '(', motivazione, ')']) if motivazione else 'Acquisto'
    )

    dbi.execute(
        """
        INSERT INTO movimenti
            (per_id_utente, importo, descrizione, effettuato_il)
        VALUES (%s, %s, %s, %s)
          RETURNING id
        """,
        (id_utente, -float(importo), motivazione, adesso()),
    )

    id_movimento = dbi.fetchone()['id']

    if id_utente in dettagli_prodotti.keys():
        dettaglio_completo = {
            'produttore': nome_produttore,
            'dettaglio': dettagli_prodotti[id_utente],
        }
    else:
        dettaglio_completo = {'produttore': nome_produttore, 'dettaglio': motivazione}

    dbi.execute(
        """
        INSERT INTO storico_ordini
        (id_utente, id_produttore, importo, consegna, dettaglio, id_movimento)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (
            id_utente,
            id_produttore,
            -float(importo),
            consegna,
            json.dumps(dettaglio_completo),
            id_movimento,
        ),
    )


def _pagamenti_ordini_chiusi():
    dbi = get_db()
    dbi.execute("""
        SELECT id_produttore, nome as nome_produttore,
               SUM(importo) as totale, consegna
        FROM storico_ordini
            INNER JOIN produttori
                ON produttori.id = storico_ordini.id_produttore
        GROUP BY id_produttore, nome, consegna
        ORDER BY consegna DESC
    """)
    ordini_chiusi = dbi.fetchall()
    dbi.execute("""
        SELECT id, id_produttore, consegna, data_pagamento
        FROM pagamenti_ordini
        ORDER BY consegna DESC
    """)
    pagamenti = dbi.fetchall()

    pagamenti_ordini_chiusi = []
    pagamenti = {
        ''.join([str(p[1]), str(p[2])]): {'id_pagamento': p[0], 'data_pagamento': p[3]}
        for p in pagamenti
    }

    for ordine in ordini_chiusi:
        k = ''.join([str(ordine['id_produttore']), str(ordine['consegna'])])
        if k in pagamenti.keys():
            pagamenti_ordini_chiusi.append(
                {
                    'id_pagamento': pagamenti.get(k)['id_pagamento'],
                    'nome_produttore': ordine['nome_produttore'],
                    'totale': ordine['totale'],
                    'consegna': ordine['consegna'],
                    'data_pagamento': pagamenti.get(k)['data_pagamento'],
                }
            )

    return pagamenti_ordini_chiusi


def _delete(id_produttore):
    # Pulisco (TRUNCATE) la tabella ordine_in_corso_ID-PRODUTTORE e le
    # relative tranche_ordini
    # Rimuovo (DELETE) la riga associata in dettagli_ordini
    get_db().execute(
        """
        TRUNCATE ordine_in_corso_{0} ;
        DELETE FROM tranche_ordini WHERE id_produttore = %s ;
        DELETE FROM dettagli_ordini WHERE id_produttore = %s ;
        """.format(id_produttore),
        [id_produttore, id_produttore],
    )


def _get_dettaglio(id_produttore):
    get_db().execute(
        """
        SELECT scadenza, consegna, minimo_ordine, nota
        FROM dettagli_ordini
        WHERE id_produttore = %s
    """,
        [id_produttore],
    )
    dettaglio = get_db().fetchone()

    if dettaglio is None:  # Non vi sono ordini aperti
        # preparo la struttura per jinja, che accede alle keys
        dettaglio = {'scadenza': '', 'consegna': '', 'minimo_ordine': '', 'nota': ''}

    return dettaglio


def get_colli_totali_pacchi(id_produttore):
    """Ritorna una lista di (id_prodotto, totali_ordinati) dove
    totali_ordinati corrisponde al numero di colli richiesti da tutti gli
    utenti, in questo modo è possibile determinare quanti colli mancano per
    chiudere un pacco"""
    get_db().execute("""
        SELECT id_prodotto, SUM(colli_richiesti) as totali_ordinati
        FROM ordine_in_corso_{0} INNER JOIN
             (SELECT * FROM listino_{0} WHERE n_min_colli > 1) AS pacchi
             ON pacchi.id = id_prodotto
        GROUP BY id_prodotto;
        """.format(id_produttore))

    return get_db().fetchall()


def get_minimo_ordine(id_produttore):
    """Ritorna il minimo_ordine corrente"""
    get_db().execute(
        'SELECT minimo_ordine FROM dettagli_ordini' ' WHERE id_produttore = %s',
        (id_produttore,),
    )
    minimo_ordine = get_db().fetchone()['minimo_ordine']
    # If NULL return default 0, per jinja
    return minimo_ordine if minimo_ordine else 0


def get_produttore(id_produttore):
    """Ritorna il produttore associato a id_produttore"""
    get_db().execute('SELECT id, nome FROM produttori WHERE id = %s', (id_produttore,))
    return get_db().fetchone()


def msg_presidio():
    """Ritorna il messaggio da dare in merito i presidi"""
    presidi = get_presidi()
    datep = [p[0] for p in presidi if p[1] == g.user['id']]
    msg = ''

    if not any([g.ruoli, g.referenze]):
        # Non ho ne ruoli ne referenze quindi devo presidiare
        prenotazioni = len(datep)
        if prenotazioni < 1:
            return (
                "Non hai ancora scelto due date di presidio, ricorda che "
                "è invitato partecipare come minimo a due presidi per"
                " essere un vero membro del GAS"
            )
        if prenotazioni == 1:
            msg = "Hai ancora un presidio da prenotare, non rimandare."

    imminente = [d for d in datep if -1 < (d - adesso()).days < 14]
    if imminente:
        return ' '.join(
            [
                msg,
                "Ricordati che hai un presidio",
                "nelle date:" if len(imminente) > 1 else "in data:",
                ', '.join([d.strftime("%d/%m/%Y") for d in imminente]),
            ]
        )

    return None


def rimuovi_ordini_inconclusi(dettagli_ordini):
    """Rimuove gli ordini che non hanno raggiunto il minimo_ordine dopo la
    data di scadenza"""
    for dett in dettagli_ordini:
        mino = float(dett['minimo_ordine'])
        if (
            dett['scadenza'] < adesso()
            and mino > 0
            and mino > sum(get_spesa_totale_utenti(dett['id_produttore']).values())
        ):
            _delete(dett['id_produttore'])


# --- Pacchi: ripartizione per ordine d'arrivo del singolo pezzo ----------
#
# I pacchi di un prodotto (n_min_colli > 1) si riempiono in ordine
# cronologico di richiesta dei pezzi: alla scadenza i pezzi in eccedenza
# (l'ultimo pacco rimasto incompleto) sono sempre gli ultimi richiesti,
# chiunque li abbia chiesti. Il "quando" di ogni pezzo sta in
# tranche_ordini (una riga per ogni aumento); le quantità restano in
# ordine_in_corso_<idp>.colli_richiesti, unica fonte di verità.


def _tranche_allineate(id_produttore):
    """{id_prodotto: {'n_min_colli': n, 'tranche': [(chiave, id_utente,
    colli), ...]}} per i prodotti a pacchi ordinati, con le tranche in
    ordine cronologico (chiave crescente).

    Tollerante ai disallineamenti tra tranche e colli_richiesti, che resta
    l'unica fonte di verità sulle quantità: se le tranche di un utente
    coprono meno pezzi di quelli richiesti (ordini aperti prima di
    tranche_ordini, o modifiche fatte altrove), la differenza vale come
    richiesta alla data effettuato_il della riga; se ne coprono di più,
    contano solo i pezzi più vecchi."""
    dbi = get_db()
    dbi.execute("""
        SELECT o.id_utente, o.id_prodotto, l.n_min_colli,
               SUM(o.colli_richiesti) AS colli,
               MIN(o.effettuato_il) AS effettuato_il
        FROM ordine_in_corso_{0} o
        INNER JOIN listino_{0} l ON l.id = o.id_prodotto
        WHERE l.n_min_colli > 1
        GROUP BY o.id_utente, o.id_prodotto, l.n_min_colli
        """.format(id_produttore))
    righe = dbi.fetchall()

    dbi.execute(
        """
        SELECT id, id_utente, id_prodotto, colli, richiesto_il
        FROM tranche_ordini WHERE id_produttore = %s
        ORDER BY richiesto_il, id
        """,
        (id_produttore,),
    )
    registrate = defaultdict(list)
    for t in dbi.fetchall():
        registrate[(t['id_prodotto'], t['id_utente'])].append(t)

    prodotti = {}
    for riga in righe:
        id_prodotto, id_utente = riga['id_prodotto'], riga['id_utente']
        prodotto = prodotti.setdefault(
            id_prodotto, {'n_min_colli': riga['n_min_colli'], 'tranche': []}
        )
        da_coprire = riga['colli']
        for t in registrate[(id_prodotto, id_utente)]:
            if da_coprire <= 0:
                break
            colli = min(t['colli'], da_coprire)
            prodotto['tranche'].append(
                ((t['richiesto_il'], 1, t['id']), id_utente, colli)
            )
            da_coprire -= colli
        if da_coprire > 0:
            prodotto['tranche'].append(
                ((riga['effettuato_il'], 0, 0), id_utente, da_coprire)
            )

    for prodotto in prodotti.values():
        prodotto['tranche'].sort(key=lambda t: t[0])
    return prodotti


def calcola_tagli(id_produttore):
    """{(id_prodotto, id_utente): pezzi} che resterebbero fuori da un pacco
    chiuso se l'ordine scadesse adesso: l'eccedenza (totale % n_min_colli,
    ovvero tutto se il primo pacco non si chiude) tolta partendo dai pezzi
    richiesti per ultimi."""
    tagli = defaultdict(int)
    for id_prodotto, prodotto in _tranche_allineate(id_produttore).items():
        totale = sum(colli for _, _, colli in prodotto['tranche'])
        eccedenza = totale % prodotto['n_min_colli']
        for _, id_utente, colli in reversed(prodotto['tranche']):
            if eccedenza <= 0:
                break
            tolti = min(colli, eccedenza)
            tagli[(id_prodotto, id_utente)] += tolti
            eccedenza -= tolti
    return dict(tagli)


def _riduci_tranche(id_produttore, id_utente, id_prodotto, colli):
    """Toglie colli pezzi dalle tranche dell'utente partendo dalle più
    recenti: chi riduce (o viene tagliato) perde i pezzi chiesti per
    ultimi e conserva il posto di quelli chiesti prima."""
    dbi = get_db()
    dbi.execute(
        """
        SELECT id, colli FROM tranche_ordini
        WHERE id_produttore = %s AND id_utente = %s AND id_prodotto = %s
        ORDER BY richiesto_il DESC, id DESC
        """,
        (id_produttore, id_utente, id_prodotto),
    )
    for tranche in dbi.fetchall():
        if colli <= 0:
            break
        if tranche['colli'] <= colli:
            dbi.execute('DELETE FROM tranche_ordini WHERE id = %s', (tranche['id'],))
            colli -= tranche['colli']
        else:
            dbi.execute(
                'UPDATE tranche_ordini SET colli = colli - %s WHERE id = %s',
                (colli, tranche['id']),
            )
            colli = 0


def registra_variazione_colli(id_produttore, id_utente, id_prodotto, prima, dopo):
    """Da chiamare quando un utente porta i pezzi richiesti di un prodotto
    da prima a dopo: un aumento diventa una nuova tranche datata adesso,
    una diminuzione toglie i pezzi chiesti per ultimi."""
    dbi = get_db()
    # Tranche in eccesso rispetto a 'prima' (disallineamento): riallinea,
    # altrimenti la nuova tranche finirebbe tra i pezzi ignorati da
    # _tranche_allineate().
    dbi.execute(
        """
        SELECT COALESCE(SUM(colli), 0) AS colli FROM tranche_ordini
        WHERE id_produttore = %s AND id_utente = %s AND id_prodotto = %s
        """,
        (id_produttore, id_utente, id_prodotto),
    )
    in_eccesso = dbi.fetchone()['colli'] - prima
    if in_eccesso > 0:
        _riduci_tranche(id_produttore, id_utente, id_prodotto, in_eccesso)

    if dopo > prima:
        dbi.execute(
            """
            INSERT INTO tranche_ordini
                (id_produttore, id_utente, id_prodotto, colli)
            VALUES (%s, %s, %s, %s)
            """,
            (id_produttore, id_utente, id_prodotto, dopo - prima),
        )
    elif dopo < prima:
        _riduci_tranche(id_produttore, id_utente, id_prodotto, prima - dopo)


def rimuovi_pacchi_inconclusi(dettagli_ordini):
    """Alla scadenza, toglie da ogni ordine i pezzi che non fanno parte di
    un pacco chiuso, secondo calcola_tagli(): i pacchi si riempiono per
    ordine d'arrivo del singolo pezzo, l'eccedenza la perde chi ha chiesto
    per ultimo. Idempotente: dopo il taglio i totali sono multipli di
    n_min_colli. Un lock per produttore evita che due richieste
    concorrenti (la pagina ordini la invoca ad ogni visita) taglino due
    volte."""
    dbi = get_db()

    for dettaglio_ordine in dettagli_ordini:
        id_produttore = dettaglio_ordine['id_produttore']

        with atomic():
            dbi.execute('SELECT pg_advisory_xact_lock(%s, 0)', (id_produttore,))
            for (id_prodotto, id_utente), taglio in calcola_tagli(
                id_produttore
            ).items():
                _riduci_tranche(id_produttore, id_utente, id_prodotto, taglio)
                dbi.execute(
                    """
                    SELECT id, colli_richiesti FROM ordine_in_corso_{0}
                    WHERE id_utente = %s AND id_prodotto = %s
                    ORDER BY id DESC
                    """.format(id_produttore),
                    (id_utente, id_prodotto),
                )
                for riga in dbi.fetchall():
                    if taglio <= 0:
                        break
                    if riga['colli_richiesti'] <= taglio:
                        dbi.execute(
                            'DELETE FROM ordine_in_corso_{0} WHERE id = %s'.format(
                                id_produttore
                            ),
                            (riga['id'],),
                        )
                        taglio -= riga['colli_richiesti']
                    else:
                        dbi.execute(
                            'UPDATE ordine_in_corso_{0}'
                            ' SET colli_richiesti = colli_richiesti - %s'
                            ' WHERE id = %s'.format(id_produttore),
                            (taglio, riga['id']),
                        )
                        taglio = 0

    return dettagli_ordini


def sollecito(func):
    """Richiesta di informazioni obbligatorie agli utenti"""

    @wraps(func)
    def decorated_function(*args, **kwargs):
        utente = get_utente_by_id(g.user['id'])
        for obbligatorio in [
            utente['nome'],
            utente['cognome'],
            utente['email'],
            utente['cf'],
        ]:
            if not obbligatorio:
                nome_associazione = current_app.config['ASSOCIAZIONE']['identita'][
                    'nome'
                ]
                flash(
                    """È richiesto compilare i campi: nome, cognome, email e
                codice fiscale, ai fini di redigere il libro soci della
                {0}""".format(nome_associazione),
                    'warning',
                )
                return redirect(url_for('auth.info_utente'))
        return func(*args, **kwargs)

    return decorated_function
