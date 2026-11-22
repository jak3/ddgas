"""Test per l'invio email via SMTP (delek.controller.posta)."""

import smtplib
import ssl

import pytest

from delek.controller import posta
from tests.conftest import messaggi_inviati


def test_invia_email_starttls_login_e_messaggio(smtp, app):
    """Connessione STARTTLS verificata, login con le credenziali MAIL_*,
    messaggio con mittente/destinatario/oggetto/corpo, chiusura."""
    with app.app_context():
        posta.invia_email('socio@test.it', 'Oggetto àè', 'Corpo con àè')

    contesto = smtp.starttls.call_args.kwargs['context']
    assert isinstance(contesto, ssl.SSLContext)
    assert contesto.verify_mode == ssl.CERT_REQUIRED
    smtp.login.assert_called_once_with('gas@test.it', 'pw-test')
    [msg] = messaggi_inviati(smtp)
    assert msg['From'] == 'GasTest <gas@test.it>'
    assert msg['To'] == 'socio@test.it'
    assert msg['Subject'] == 'Oggetto àè'
    assert msg.get_content().strip() == 'Corpo con àè'
    smtp.quit.assert_called_once()


def test_mittente_di_default_e_l_account(smtp, app):
    app.config['MAIL_FROM'] = None
    with app.app_context():
        posta.invia_email('socio@test.it', 'x', 'y')
    assert messaggi_inviati(smtp)[0]['From'] == 'gas@test.it'


def test_credenziali_mancanti_sollevano_senza_connettersi(smtp, app):
    """Senza MAIL_USERNAME/MAIL_PASSWORD non si tenta nemmeno la
    connessione: il chiamante riceve un'eccezione e decide cosa fare."""
    app.config['MAIL_PASSWORD'] = None
    with app.app_context(), pytest.raises(RuntimeError):
        posta.invia_email('socio@test.it', 'x', 'y')
    assert smtp.send_message.call_count == 0


def test_login_fallito_chiude_la_connessione(smtp, app):
    smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, b'no')
    with app.app_context(), pytest.raises(smtplib.SMTPAuthenticationError):
        posta.invia_email('socio@test.it', 'x', 'y')
    smtp.quit.assert_called_once()
    assert smtp.send_message.call_count == 0
