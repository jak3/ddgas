"""Test per l'autenticazione: normalizzazione Unicode (NFC) della password
al login, e reset della password (/auth/smemo) che non deve andare in
Errore 500 se l'invio email fallisce."""

import smtplib
import unicodedata

from tests.conftest import get_csrf_token, messaggi_inviati


def _registra(client, username, password, email):
    token = get_csrf_token(client, '/auth/register')
    return client.post(
        '/auth/register',
        data={
            'username': username,
            'password': password,
            'email': email,
            'nome': 'Test',
            'cognome': 'Test',
            'cf': 'TSTTST00A00A000A',
            'telefono': '',
            'csrf_token': token,
        },
    )


def test_login_password_accentata_forma_diversa_da_registrazione(client):
    """Password registrata in forma NFD (tipica di certi input iOS/macOS),
    login con la stessa password visiva ma in forma NFC (tipica di
    Android/Windows): deve comunque riuscire."""
    password_nfd = unicodedata.normalize('NFD', 'perché123')
    password_nfc = unicodedata.normalize('NFC', 'perché123')
    assert password_nfd != password_nfc, (
        'la password di test deve avere davvero due forme diverse, '
        'altrimenti il test non verifica nulla'
    )

    resp = _registra(client, 'utente_accenti', password_nfd, 'accenti@test.it')
    assert resp.status_code == 200, resp.data
    assert (
        b'attivazione' in resp.data.lower()
        or b'Grazie' in resp.data
        or resp.request.path == '/auth/register'
    )

    token = get_csrf_token(client, '/auth/login')
    resp = client.post(
        '/auth/login',
        data={
            'username': 'utente_accenti',
            'password': password_nfc,
            'csrf_token': token,
        },
    )
    assert resp.status_code == 302, (
        'login fallito nonostante la password sia la stessa (solo in una'
        ' forma Unicode diversa): {0}'.format(resp.data)
    )
    assert b'Username o password errati' not in resp.data


def test_login_password_sbagliata_resta_rifiutato(client):
    """Non-regressione: la normalizzazione non deve indebolire il
    controllo, una password davvero diversa continua a essere respinta."""
    resp = _registra(
        client, 'utente_sbagliato', 'passwordcorretta123', 'sbagliato@test.it'
    )
    assert resp.status_code == 200, resp.data

    token = get_csrf_token(client, '/auth/login')
    resp = client.post(
        '/auth/login',
        data={
            'username': 'utente_sbagliato',
            'password': 'unaltrapassword456',
            'csrf_token': token,
        },
    )
    assert resp.status_code == 200, resp.data
    assert b'Username o password errati' in resp.data


def _post_smemo(client, username, email):
    token = get_csrf_token(client, '/auth/smemo')
    return client.post(
        '/auth/smemo',
        data={
            'username': username,
            'email': email,
            'csrf_token': token,
        },
    )


def test_smemo_invio_email_fallito_non_genera_500(smtp, client, moderatore):
    """Regressione: un invio fallito (allora i crediti SendGrid esauriti,
    401 "Maximum credits exceeded"; ora ad es. credenziali SMTP revocate)
    arrivava fino a Flask come Errore 500. Ora l'utente deve ricevere la
    pagina con un avviso che l'email non è partita."""
    smtp.login.side_effect = smtplib.SMTPAuthenticationError(
        535, b'Username and Password not accepted'
    )

    resp = _post_smemo(client, 'modtest', 'mod@test.it')

    assert smtp.send_message.call_count == 0
    assert resp.status_code == 200, resp.status_code
    assert 'Non è stato possibile inviare' in resp.data.decode('utf8')
    assert 'avvenuta con successo' not in resp.data.decode('utf8')


def test_smemo_invio_riuscito_redirige_al_login(smtp, client, moderatore):
    """Non-regressione: con invio riuscito si torna al login e l'email
    contiene il link di reset con il token."""
    resp = _post_smemo(client, 'modtest', 'mod@test.it')

    assert resp.status_code == 302, resp.data
    assert '/auth/login' in resp.headers['Location']
    [msg] = messaggi_inviati(smtp)
    assert msg['To'] == 'mod@test.it'
    assert msg['From'] == 'GasTest <gas@test.it>'
    assert '/auth/reset?token=' in msg.get_content()
