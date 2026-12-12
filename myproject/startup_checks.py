"""
startup_checks.py — weigeren te starten met een bekende sleutel of een bekend wachtwoord.

Tot 0.40.5 viel de toepassing zonder `instance/config.json` (verse installatie, map niet
gemount) stil terug op de sessiesleutel "supersecretkey" en maakte ze een beheerder met het
wachtwoord "admin". Er volgde alleen een logregel; sessies waren dan te vervalsen.

Voor lokale ontwikkeling bestaat de uitdrukkelijke vlag YASAFLASKIFIED_ALLOW_INSECURE_DEFAULTS=1.
"""
from __future__ import annotations

_PLAATSHOUDER = "VERANDER_DIT"
DEFAULT_SECRET_KEY = "supersecretkey"
DEFAULT_ADMIN_PASSWORD = "admin"


class InsecureDefaults(RuntimeError):
    pass


def _onecht(waarde, standaard) -> bool:
    return (not waarde) or waarde == standaard or str(waarde).startswith(_PLAATSHOUDER)


def check_secret_key(secret_key, allow_insecure: bool) -> None:
    if _onecht(secret_key, DEFAULT_SECRET_KEY) and not allow_insecure:
        raise InsecureDefaults(
            "SECRET_KEY ontbreekt of is de standaardwaarde. Zet SECRET_KEY in "
            "instance/config.json of YASAFLASKIFIED_SECRET_KEY in de omgeving. Alleen voor "
            "lokale ontwikkeling: YASAFLASKIFIED_ALLOW_INSECURE_DEFAULTS=1.")


def check_admin_password(password, allow_insecure: bool) -> None:
    if _onecht(password, DEFAULT_ADMIN_PASSWORD) and not allow_insecure:
        raise InsecureDefaults(
            "Er moet een beheerder aangemaakt of hersteld worden, maar ADMIN_PASSWORD ontbreekt "
            "of is de standaardwaarde. Zet ADMIN_PASSWORD in instance/config.json. Alleen voor "
            "lokale ontwikkeling: YASAFLASKIFIED_ALLOW_INSECURE_DEFAULTS=1.")


SECRET_KEY_FILE = "secret_key"


def is_real_secret(waarde, standaard=DEFAULT_SECRET_KEY) -> bool:
    return not _onecht(waarde, standaard)


def load_or_create_secret_key(directory: str) -> str:
    """Lees de sessiesleutel uit `directory/secret_key`, of maak er één aan (mode 600).

    Een installatie die tot 0.40.5 ongemerkt op de standaardsleutel draaide, moet na de
    bijwerking blijven starten: weigeren zou elke gebruiker buitensluiten. Ze krijgt daarom een
    eigen willekeurige sleutel, bewaard naast de gebruikersdatabank zodat alle webprocessen en
    workers dezelfde lezen en hij een herstart overleeft. Gebruikers melden één keer opnieuw aan.

    O_EXCL maakt het aanmaken veilig wanneer meerdere processen tegelijk starten: wie verliest,
    leest de sleutel van de winnaar.
    """
    import os
    import secrets
    import time

    pad = os.path.join(directory, SECRET_KEY_FILE)
    os.makedirs(directory, exist_ok=True)
    try:
        fd = os.open(pad, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    for _ in range(50):               # de winnaar kan nog aan het schrijven zijn
        with open(pad) as f:
            sleutel = f.read().strip()
        if len(sleutel) >= 32:
            return sleutel
        time.sleep(0.1)
    raise InsecureDefaults(f"{pad} bestaat maar bevat geen bruikbare sleutel.")
