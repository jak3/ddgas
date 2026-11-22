"""Invio email via SMTP (Google Workspace / Gmail, o qualsiasi altro
provider SMTP: basta cambiare le config vars MAIL_*, non il codice).

Config (env var -> app.config):
    MAIL_SERVER    host SMTP (default smtp.gmail.com)
    MAIL_PORT      porta STARTTLS (default 587)
    MAIL_USERNAME  account con cui autenticarsi
    MAIL_PASSWORD  per Google: una "password per le app", non quella
                   dell'account
    MAIL_FROM      mittente, es. "GasMa <noreply@dominio.it>" (default
                   MAIL_USERNAME). Con Gmail deve essere l'account stesso o
                   un suo alias configurato, altrimenti viene riscritto.

Ogni funzione solleva eccezione se l'invio fallisce: è il chiamante a
decidere se loggare e proseguire o mostrare un errore all'utente."""

import smtplib
import ssl
from contextlib import contextmanager
from email.message import EmailMessage

from flask import current_app

TIMEOUT_SECONDI = 15  # ben sotto il limite di 30s per richiesta di Heroku


class ConnessioneSMTP:
    """Una connessione SMTP autenticata, riusabile per più invii (es. i
    promemoria a tutti i destinatari di un ordine) senza ripetere login."""

    def __init__(self, smtp, mittente):
        self._smtp = smtp
        self._mittente = mittente

    def invia(self, destinatario, oggetto, corpo):
        msg = EmailMessage()
        msg['From'] = self._mittente
        msg['To'] = destinatario
        msg['Subject'] = oggetto
        msg.set_content(corpo)
        self._smtp.send_message(msg)


@contextmanager
def connessione_smtp():
    """Apre una connessione STARTTLS autenticata con i parametri MAIL_*
    della config. Solleva se mancano le credenziali o il login fallisce."""
    config = current_app.config
    username = config.get('MAIL_USERNAME')
    password = config.get('MAIL_PASSWORD')
    if not username or not password:
        raise RuntimeError('MAIL_USERNAME/MAIL_PASSWORD non configurate')

    smtp = smtplib.SMTP(
        config.get('MAIL_SERVER') or 'smtp.gmail.com',
        int(config.get('MAIL_PORT') or 587),
        timeout=TIMEOUT_SECONDI,
    )
    try:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(username, password)
        yield ConnessioneSMTP(smtp, config.get('MAIL_FROM') or username)
    finally:
        try:
            smtp.quit()
        except smtplib.SMTPException:
            smtp.close()


def invia_email(destinatario, oggetto, corpo):
    """Invio singolo: apre la connessione, invia, chiude."""
    with connessione_smtp() as conn:
        conn.invia(destinatario, oggetto, corpo)
