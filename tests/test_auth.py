"""Test per il reset della password (/auth/smemo): un invio email
fallito non deve diventare un Errore 500."""

import smtplib

from tests.conftest import get_csrf_token, messaggi_inviati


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
