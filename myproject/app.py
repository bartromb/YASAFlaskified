"""
app.py — YASAFlaskified (see version.py for version)
Automatische slaap- én pneumologische scoring via YASA + Flask

Originele code volledig bewaard (auth, chunked upload, EDFProcessor).
v7:   Uitgebreide YASA-analyses, kanaalkeuze UI, PDF, Excel, job-polling.
v7.1: Pneumo-scoring (AHI, apnea-types, SpO2, positie, PLM, snurk),
      respiratoir kanaalkeuze, patiëntgegevens formulier,
      klinisch PSG-rapport (conform ASZ Aalst lay-out).

Domeinen: sleepai.be / sleepai.eu
"""

# ── matplotlib config-map VOOR alle andere imports ──────────────
import os
import re
from pathlib import Path


def _init_mplconfigdir() -> str:
    mpl_dir = os.environ.get("MPLCONFIGDIR")
    if not mpl_dir:
        for candidate in (
            "/data/slaapkliniek/.mplconfig",
            "/tmp/yasaflaskified-mplconfig",
        ):
            try:
                os.makedirs(candidate, exist_ok=True)
                mpl_dir = candidate
                break
            except Exception:
                continue
        if not mpl_dir:
            mpl_dir = "/tmp"
        os.environ["MPLCONFIGDIR"] = mpl_dir
    try:
        os.makedirs(mpl_dir, exist_ok=True)
    except Exception:
        pass
    return mpl_dir


_MPLCONFIGDIR = _init_mplconfigdir()

# ── Standaard imports ────────────────────────────────────────────
import logging

logger = logging.getLogger('yasaflaskified')
import json
import traceback
import uuid
import warnings
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler

import matplotlib
import numpy as np
import pandas as pd
import yasa

matplotlib.use("Agg")
from urllib.parse import urlparse

import matplotlib.pyplot as plt
from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFError, CSRFProtect
from hypno_timeline import timeline_of
from job_store import job_lock, resolve_edf_path, write_json_atomic

# Pneumo-analyse (nieuw v7.1)
from pneumo_analysis import detect_channels as pneumo_detect_channels
from redis import Redis
from report_logo import find_report_logo, job_id_of_logo, save_report_logo
from result_shape import (
    fmt_index,
    normalize_results,
    report_language,
    respiratory_view,
    split_state,
    with_rem_latency,
)
from rq import Queue
from rq.job import Job as RQJob  # `Job` is de DB-tabel; dit is de RQ-job
from rq.job import NoSuchJobError
from sqlalchemy import text
from startup_checks import (
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_SECRET_KEY,
    InsecureDefaults,
    check_admin_password,
    check_secret_key,
    is_real_secret,
    load_or_create_secret_key,
)
from version import PSGSCORING_VERSION
from version import __version__ as APP_VERSION
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

warnings.filterwarnings("ignore", category=FutureWarning)


# ═══════════════════════════════════════════════════════════════
# CONFIGURATIE  (config.json + omgevingsvariabelen)
# ═══════════════════════════════════════════════════════════════

config = {}
# Resolution order:
#   1. /data/slaapkliniek/instance/config.json  (deploy.sh writes here
#      with real SECRET_KEY and ADMIN_PASSWORD; mounted into the
#      container as a volume — survives image rebuilds)
#   2. instance/config.json                     (same file, relative,
#      for local dev where CWD is the repo root)
#   3. config.json                              (the baked-in template
#      copy from Dockerfile; only contains VERANDER_DIT_* placeholders)
_CONFIG_CANDIDATES = (
    "/data/slaapkliniek/instance/config.json",
    "instance/config.json",
    "config.json",
)
for _candidate in _CONFIG_CANDIDATES:
    try:
        with open(_candidate, "r") as _f:
            config = json.load(_f)
        break
    except FileNotFoundError:
        continue
# If the only file we found is the template (placeholders still in
# place), discard it — falling back to env vars / safe defaults is
# preferable to using literal VERANDER_DIT_* as a password.
if config.get("ADMIN_PASSWORD", "").startswith("VERANDER_DIT"):
    config = {}

app = Flask(__name__)


def _cfg(key, default=None):
    env_key = f"YASAFLASKIFIED_{key}"
    if env_key in os.environ:
        return os.environ.get(env_key)
    return config.get(key, default)


# v0.38.7: landingspagina met twee tegels ("Onderzoek aanvragen" voor
# verwijzers, "EDF analyseren" voor slaapprofessionals) -- alleen op de hosts
# hieronder. Op sleepai.be/.eu (internationaal, onderzoek) blijft "/" de
# productpagina met ingebedde login: de verwijzerstegel is een AZORG-zaak.
# config.json: lijst of komma-string; env: komma-string.
def _hosts_from_cfg(value) -> frozenset:
    if isinstance(value, str):
        value = value.split(",")
    return frozenset(h.strip().lower() for h in (value or []) if h and h.strip())


LANDING_HOSTS = _hosts_from_cfg(_cfg("LANDING_HOSTS", "slaapkliniek.be,www.slaapkliniek.be"))
VERWIJZERS_URL = str(_cfg("VERWIJZERS_URL", "https://verwijzers.slaapkliniek.be")).rstrip("/")


# v0.38.9: het applicatiestandaard-profiel uit de configuratie, één bron voor de
# voorselectie in de kanaalkeuze (channel_select.html), de formulier-terugval
# (upload) en de worker (tasks.py). Een gebruiker met `default_profile` (per
# gebruiker, door een admin gezet) gaat daar nog altijd boven. Tot 0.38.8 stond
# `aasm_v3_rec` op drie plaatsen hardgecodeerd; "standaard voor alle scoorders"
# veranderen vroeg dan een release. config.json: "DEFAULT_SCORING_PROFILE";
# env: YASAFLASKIFIED_DEFAULT_SCORING_PROFILE. Een naam die niet in de
# psgscoring-registry staat (of een reproductie-/legacy-profiel) valt luid
# terug op aasm_v3_rec: liever de bekende standaard dan een stille 500.
def _default_scoring_profile() -> str:
    gevraagd = str(_cfg("DEFAULT_SCORING_PROFILE", "aasm_v3_rec") or "aasm_v3_rec").strip()
    try:
        from psgscoring.profiles import PROFILES, resolve_profile_name
        naam = resolve_profile_name(gevraagd)
        if naam in PROFILES and PROFILES[naam].family in ("clinical", "exploratory"):
            return naam
        logging.getLogger(__name__).warning(
            "DEFAULT_SCORING_PROFILE=%r is geen selecteerbaar profiel; terugval op aasm_v3_rec", gevraagd)
    except Exception as e:  # noqa: BLE001 — registry niet laadbaar: standaard aanhouden
        logging.getLogger(__name__).warning("DEFAULT_SCORING_PROFILE niet te valideren (%s); aasm_v3_rec", e)
    return "aasm_v3_rec"


app.config["DEFAULT_SCORING_PROFILE"] = _default_scoring_profile()


# Paden
app.config["UPLOAD_FOLDER"]    = _cfg("UPLOAD_FOLDER",    "/data/slaapkliniek/uploads")
app.config["PROCESSED_FOLDER"] = _cfg("PROCESSED_FOLDER", "/data/slaapkliniek/processed")

# Flask core
_ALLOW_INSECURE = os.environ.get("YASAFLASKIFIED_ALLOW_INSECURE_DEFAULTS") == "1"
# De installatiegidsen lieten jarenlang `SECRET_KEY=...` in .env zetten, terwijl de code alleen
# YASAFLASKIFIED_SECRET_KEY las: zo'n installatie draaide ongemerkt op de standaardsleutel.
# De kale naam telt daarom mee als laatste bron.
app.config["SECRET_KEY"]         = (_cfg("SECRET_KEY") or os.environ.get("SECRET_KEY")
                                    or DEFAULT_SECRET_KEY)
# Geen stille terugval meer op een bekende sleutel. Een installatie zonder eigen sleutel krijgt
# er één, bewaard naast de gebruikersdatabank: weigeren te starten zou bestaande gebruikers
# buitensluiten. Alleen als die map niet beschrijfbaar is, start de toepassing niet.
if not is_real_secret(app.config["SECRET_KEY"]) and not _ALLOW_INSECURE:
    _db_uri = str(_cfg("SQLALCHEMY_DATABASE_URI", "sqlite:////data/slaapkliniek/instance/users.db"))
    _sleutelmap = (os.path.dirname(_db_uri[len("sqlite:///"):])
                   if _db_uri.startswith("sqlite:////") else "instance")
    try:
        app.config["SECRET_KEY"] = load_or_create_secret_key(_sleutelmap)
    except OSError as _e:
        raise InsecureDefaults(
            "SECRET_KEY ontbreekt of is de standaardwaarde, en er kon geen sleutel bewaard "
            f"worden in {_sleutelmap} ({_e}). Zet SECRET_KEY in instance/config.json of "
            "YASAFLASKIFIED_SECRET_KEY in de omgeving.") from _e
    logger.warning("Geen eigen SECRET_KEY geconfigureerd: sleutel uit %s/secret_key in gebruik",
                   _sleutelmap)
check_secret_key(app.config["SECRET_KEY"], allow_insecure=_ALLOW_INSECURE)
if app.config["SECRET_KEY"] == DEFAULT_SECRET_KEY:
    logger.warning("ONVEILIG: standaard-SECRET_KEY in gebruik (YASAFLASKIFIED_ALLOW_INSECURE_DEFAULTS=1)")
# 2 GB. Een BDF is ~1,5x zo groot als dezelfde opname in EDF (24-bit
# tegen 16-bit), en een nacht van 11 uur met 27 kanalen komt op ~550 MB.
# De grens van 500 MB weigerde die bestanden.
app.config["MAX_CONTENT_LENGTH"] = int(_cfg("MAX_CONTENT_LENGTH", 2 * 1024 * 1024 * 1024))
app.config["MPLCONFIGDIR"]       = _cfg("MPLCONFIGDIR", os.environ.get("MPLCONFIGDIR", _MPLCONFIGDIR))

# Database
app.config["SQLALCHEMY_DATABASE_URI"]        = _cfg(
    "SQLALCHEMY_DATABASE_URI",
    "sqlite:////data/slaapkliniek/instance/users.db",
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = bool(config.get("SQLALCHEMY_TRACK_MODIFICATIONS", False))

# Sessie
app.config.update(
    SESSION_COOKIE_HTTPONLY   = True,
    SESSION_COOKIE_SAMESITE   = "Lax",
    SESSION_COOKIE_SECURE     = _cfg("SESSION_COOKIE_SECURE", "0") == "1",
    # Het onthoud-cookie leeft 7 dagen; zonder Secure ging het ook over http mee.
    REMEMBER_COOKIE_SECURE    = _cfg("SESSION_COOKIE_SECURE", "0") == "1",
    PERMANENT_SESSION_LIFETIME = timedelta(hours=int(_cfg("SESSION_LIFETIME_HOURS", 24))),
    REMEMBER_COOKIE_DURATION   = timedelta(days=7),
    REMEMBER_COOKIE_HTTPONLY   = True,
    REMEMBER_COOKIE_SAMESITE   = "Lax",
    WTF_CSRF_TIME_LIMIT       = 3600,
)

# Mappen aanmaken
for _d in [
    app.config["UPLOAD_FOLDER"],
    app.config["PROCESSED_FOLDER"],
    os.path.dirname(app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:////", "/")),
]:
    os.makedirs(_d, exist_ok=True)


# ═══════════════════════════════════════════════════════════════
# EXTENSIES
# ═══════════════════════════════════════════════════════════════

db            = SQLAlchemy(app)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
csrf          = CSRFProtect(app)
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"

# Redis + RQ
_redis_host = _cfg("REDIS_HOST", "localhost")
_redis_port = int(_cfg("REDIS_PORT", 6379))
try:
    redis_conn = Redis(host=_redis_host, port=_redis_port, decode_responses=False)
    redis_conn.ping()
except Exception as _e:
    logger.warning("Redis niet bereikbaar bij opstarten: %s", _e)
    redis_conn = Redis(host=_redis_host, port=_redis_port, decode_responses=False)

queue = Queue(connection=redis_conn)

# Rate limiting
if _cfg("ENABLE_RATE_LIMITING", True):
    limiter = Limiter(
        app=app,
        key_func=get_remote_address,
        default_limits=["10000 per hour", "100000 per day"],
        storage_uri=f"redis://{_redis_host}:{_redis_port}",
    )
else:
    limiter = Limiter(app=app, key_func=get_remote_address, enabled=False)


# ═══════════════════════════════════════════════════════════════
# LOGGING
# ═══════════════════════════════════════════════════════════════

_log_file = _cfg("LOG_FILE", "/var/log/yasaflaskified/app.log")
os.makedirs(os.path.dirname(_log_file), exist_ok=True)

_formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
_fh = RotatingFileHandler(_log_file, maxBytes=5_000_000, backupCount=3)
_fh.setFormatter(_formatter)
_ch = logging.StreamHandler()
_ch.setFormatter(_formatter)

_log_level = getattr(logging, _cfg("LOG_LEVEL", "INFO"))
logging.basicConfig(level=_log_level, handlers=[_fh, _ch])
app.logger.setLevel(_log_level)
app.logger.addHandler(_fh)


# ═══════════════════════════════════════════════════════════════
# DATABASE MODELLEN  (v9.1 + v12)
# ═══════════════════════════════════════════════════════════════

class Site(db.Model):
    """Ziekenhuis / locatie. Elke user behoort tot max. 1 site."""
    id        = db.Column(db.Integer, primary_key=True)
    name      = db.Column(db.String(200), nullable=False)
    address   = db.Column(db.String(300), default="")
    phone     = db.Column(db.String(50),  default="")
    email     = db.Column(db.String(150), default="")
    logo_path = db.Column(db.String(300), default="")
    url       = db.Column(db.String(200), default="")
    language  = db.Column(db.String(5),   default="en")
    # v0.23.0: studieprofiel-set als JSON-tekst. Eén kolom in plaats van vier,
    # omdat de vorm nog beweegt en een half-gevulde set niets betekent: primair
    # profiel, vergelijkingsgroep of -lijst, en of exploratory mee mag.
    # NULL = huidig gedrag (geen studievergelijking, klinisch rapport ongewijzigd).
    study_profile_set = db.Column(db.Text, nullable=True)
    users     = db.relationship("User", backref="site", lazy=True)

    def to_config_dict(self):
        return {
            "name":      self.name,
            "address":   self.address,
            "phone":     self.phone,
            "email":     self.email,
            "logo_path": self.logo_path,
            "url":       self.url,
        }


class User(UserMixin, db.Model):
    """
    Rollen (v9.1):
      admin  — volledige toegang, alle sites, gebruikersbeheer overal
      site   — beheert één site: eigen patiënten + gebruikers aanmaken
      user   — uploaden + eigen resultaten + resultaten eigen site (r/o)
    """
    id       = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(150), unique=True, nullable=False)
    password = db.Column(db.String(150), nullable=False)
    role     = db.Column(db.String(20),  nullable=False, default="user")
    site_id  = db.Column(db.Integer, db.ForeignKey("site.id"), nullable=True)
    language = db.Column(db.String(5),   nullable=False, default="en")
    # v0.19.0: welk scoringsprofiel deze gebruiker voorgeselecteerd krijgt.
    # NULL = de applicatiestandaard. Bewust nullable en zonder DB-default: een
    # bestaande gebruiker mag hier niets van merken, en een profiel dat later
    # uit psgscoring verdwijnt mag geen kapotte selectie achterlaten — dat
    # wordt bij het renderen afgevangen.
    default_profile = db.Column(db.String(64), nullable=True)

    @property
    def is_admin(self):
        return self.role == "admin"

    @property
    def is_site_manager(self):
        return self.role in ("admin", "site")

    @property
    def can_see_all_sites(self):
        return self.role == "admin"

    @property
    def site_config(self):
        return self.site.to_config_dict() if self.site else None


# Sentinel: onderscheidt "geen site_id meegegeven" van "site_id is None"
# (None is een geldige waarde — een user zonder site).
_UNSET = object()


class Job(db.Model):
    """
    Job-registry: de autorisatiebron voor alles met een <job_id>.

    Vóór deze tabel leefde die informatie uitsluitend in
    {job_id}_results.json / {job_id}_config.json op schijf, waardoor elke
    toegangscontrole een best-effort bestandslezing was. De JSON-velden
    blijven ongewijzigd bestaan — deze tabel staat ernaast, niet in de plaats.

    Single writer: alleen de webapp schrijft hier. De RQ-workers (tasks.py)
    raken de DB niet aan; dat voorkomt SQLite-lockcontentie met 8 workers.

    `archived` staat hier voor toekomstig gebruik; archiveren gebeurt nog
    steeds via het {job_id}.archived markerbestand.
    """
    id             = db.Column(db.Integer, primary_key=True)
    job_id         = db.Column(db.String(64), unique=True, nullable=False, index=True)
    owner_id       = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    owner_username = db.Column(db.String(150), nullable=True)   # gedenormaliseerd, legacy-compat
    site_id        = db.Column(db.Integer, db.ForeignKey("site.id"), nullable=True, index=True)
    filename       = db.Column(db.String(300), default="")
    status         = db.Column(db.String(30), default="submitted")
    archived       = db.Column(db.Boolean, default=False, nullable=False)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    def __repr__(self):
        return f"<Job {self.job_id} owner={self.owner_username} site={self.site_id}>"


def _register_job(job_id, user, filename="", status="submitted", site_id=_UNSET):
    """
    Maak of werk de Job-rij bij. Idempotent: bestaat de rij al mét eigenaar, dan
    blijven eigenaar en site staan en worden alleen bestandsnaam en status bijgewerkt.

    Faalt nooit hard — een DB-probleem mag een upload niet blokkeren; de
    toegangscontrole valt dan terug op de JSON-fallback (JOB_ACCESS_STRICT=0).
    """
    try:
        row = Job.query.filter_by(job_id=job_id).first()
        if row is None:
            row = Job(job_id=job_id)
            db.session.add(row)
        # Eigenaar en site van een bestaande studie veranderen hier nooit. Tot 0.40.5 schreef
        # elke aanroep ze over, zodat wie /analyze postte op andermans job-id eigenaar werd.
        _heeft_eigenaar = bool(row.owner_id is not None or row.owner_username)
        if not _heeft_eigenaar:
            if user is not None and getattr(user, "is_authenticated", False):
                row.owner_id       = user.id
                row.owner_username = user.username
                if site_id is _UNSET:
                    row.site_id = user.site_id
            if site_id is not _UNSET:
                row.site_id = site_id
        if filename:
            row.filename = filename[:300]
        if status:
            row.status = status
        db.session.commit()
        return row
    except Exception as e:
        db.session.rollback()
        logger.error("Job-registratie mislukt voor %s: %s", job_id, e)
        return None


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))


# ═══════════════════════════════════════════════════════════════
# HULPKLASSEN — origineel volledig bewaard
# ═══════════════════════════════════════════════════════════════

class UploadError(Exception):
    pass


class EDFProcessingError(Exception):
    pass


def validate_password_strength(password):
    if not _cfg("REQUIRE_STRONG_PASSWORDS", True):
        return True, "Password accepted"
    if len(password) < 8:
        return False, "Password must be at least 8 characters long"
    if not re.search(r"[A-Z]", password):
        return False, "Password must contain at least one uppercase letter"
    if not re.search(r"[a-z]", password):
        return False, "Password must contain at least one lowercase letter"
    if not re.search(r"\d", password):
        return False, "Password must contain at least one number"
    return True, "Password is strong"


# file_id komt rechtstreeks van de browser en wordt in bestandsnamen
# geïnterpoleerd. Alleen deze tekens toelaten houdt "../" (en nulbytes,
# absolute paden, spaties) buiten elk afgeleid pad. Dekt beide vormen die
# de frontend genereert: crypto.randomUUID() en het
# `${Date.now()}-${Math.random().toString(36)}`-alternatief.
_FILE_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def upload_key(owner_id, file_id, suffix):
    """`upl:{gebruiker}:{file_id}_{suffix}` — nooit te verwarren met `{job_id}_{suffix}`."""
    return f"upl:{owner_id if owner_id is not None else '-'}:{file_id}_{suffix}"


class FileUploadHandler:
    """Chunked upload — volledig origineel bewaard."""

    def __init__(self, upload_dir, redis_connection, owner_id=None):
        self.upload_dir = upload_dir
        self.redis_conn = redis_connection
        # Uploads leven in een eigen naamruimte per gebruiker. Tot 0.40.5 deelden `file_id`
        # (door de browser gekozen) en `job_id` de sleutel `{id}_filepath`: een upload met een
        # zelfgekozen id werd daarmee een geldig job-id voor /analyze, en /parse_file nam het
        # bestand van een andere gebruiker aan.
        self.owner_id = owner_id
        os.makedirs(upload_dir, exist_ok=True)

    def key(self, file_id, suffix):
        """Redis-sleutel van een upload, gebonden aan de gebruiker."""
        return upload_key(self.owner_id, file_id, suffix)

    def _chunk_name(self, file_id, chunk_index):
        eigen = f"u{self.owner_id}_" if self.owner_id is not None else ""
        return f"{eigen}{file_id}_chunk_{chunk_index}"

    def _safe_path(self, name):
        """Los `name` op binnen upload_dir en weiger alles wat eruit ontsnapt."""
        base = os.path.realpath(self.upload_dir)
        p    = os.path.realpath(os.path.join(base, name))
        if p != base and not p.startswith(base + os.sep):
            raise UploadError("Invalid path")
        return p

    def validate_chunk_params(self, file_id, chunk_index, total_chunks, original_filename):
        if not file_id or not isinstance(file_id, str) or not _FILE_ID_RE.match(file_id):
            raise UploadError("Invalid file_id")
        if not isinstance(chunk_index, int) or chunk_index < 0:
            raise UploadError("Invalid chunk_index")
        if not isinstance(total_chunks, int) or total_chunks < 1:
            raise UploadError("Invalid total_chunks")
        if chunk_index >= total_chunks:
            raise UploadError("chunk_index must be less than total_chunks")
        if not original_filename:
            raise UploadError("Missing original_filename")
        return True

    def sanitize_filename(self, filename):
        filename = secure_filename(filename.strip())
        filename = os.path.basename(filename)
        # .edf en .bdf allebei toegestaan. De extensie MOET behouden blijven:
        # de rest van de keten kiest er de lezer mee, en een BDF die .edf gaat
        # heten wordt daarna als 16-bit gelezen -- plausibele, onjuiste
        # amplitudes in plaats van een hoorbare fout.
        if not is_signal_file(filename):
            filename = f"{filename}.edf"
        if len(filename) > 255:
            raise UploadError("Filename too long")
        if not filename or filename in (".edf", ".bdf"):
            raise UploadError("Invalid filename")
        return filename

    def save_chunk(self, file_id, chunk_index, chunk_file):
        chunk_path = self._safe_path(self._chunk_name(file_id, chunk_index))
        try:
            chunk_file.save(chunk_path)
            logger.info(f"Saved chunk {chunk_index} for file_id {file_id}")
            return chunk_path
        except Exception as e:
            logger.error(f"Failed to save chunk {chunk_index}: {e}")
            raise UploadError(f"Failed to save chunk: {str(e)}")

    def assemble_file(self, file_id, total_chunks, final_filename):
        _ext = signal_extension(final_filename)
        # De opname krijgt op schijf een eigen willekeurige naam. Onder de oorspronkelijke naam
        # konden twee uploads met dezelfde naam elkaar overschrijven (de uitwijknaam telde in
        # hele seconden), waarna de studie van de ene patiënt op de signalen van de andere
        # rekende; bovendien draagt de oorspronkelijke naam vaak een naam of dossiernummer.
        # De oorspronkelijke naam blijft bewaard in de Job-rij, voor de weergave.
        _stam = uuid.uuid4().hex
        assembled_path = self._safe_path(f"{_stam}_assembled{_ext}")
        final_path     = self._safe_path(f"{_stam}{_ext}")
        try:
            with open(assembled_path, "wb") as af:
                for i in range(total_chunks):
                    chunk_path = self._safe_path(self._chunk_name(file_id, i))
                    if not os.path.exists(chunk_path):
                        raise FileNotFoundError(f"Missing chunk {i}")
                    with open(chunk_path, "rb") as cf:
                        af.write(cf.read())
                    os.remove(chunk_path)
            os.rename(assembled_path, final_path)
            logger.info("Upload samengevoegd: %s", os.path.basename(final_path))
            return final_path
        except Exception as e:
            if os.path.exists(assembled_path):
                os.remove(assembled_path)
            for i in range(total_chunks):
                try:
                    cp = self._safe_path(self._chunk_name(file_id, i))
                    if os.path.exists(cp):
                        os.remove(cp)
                except Exception:
                    pass
            logger.error(f"Assembly failed: {e}")
            raise UploadError(f"Failed to assemble file: {str(e)}")

    def update_progress(self, file_id, progress):
        try:
            self.redis_conn.set(self.key(file_id, "progress"), progress, ex=3600)
        except Exception as e:
            logger.warning(f"Failed to update progress: {e}")

    def mark_completed(self, file_id, filepath, original_name=""):
        try:
            self.redis_conn.set(self.key(file_id, "filepath"), filepath, ex=3600)
            self.redis_conn.set(self.key(file_id, "origname"), original_name or "", ex=3600)
            self.redis_conn.set(self.key(file_id, "completed"), 1, ex=3600)
            self.redis_conn.set(self.key(file_id, "progress"), 100, ex=3600)
        except Exception as e:
            logger.warning(f"Failed to mark completed: {e}")


class EDFProcessor:
    """Originele EDF-verwerking — volledig bewaard voor achterwaartse compatibiliteit."""

    def __init__(self, mpl_config_dir=None):
        if mpl_config_dir:
            plt.rcParams["savefig.directory"] = mpl_config_dir

    def parse_channels(self, filepath):
        try:
            edf      = read_raw_signal(filepath, preload=False, verbose=False)
            channels = edf.info["ch_names"]
            eeg_ch   = self._identify_eeg_channels(channels)
            eog_ch   = self._identify_eog_channels(channels)
            emg_ch   = self._identify_emg_channels(channels)
            ecg_ch   = self._identify_ecg_channels(channels)
            other_ch = [ch for ch in channels if ch not in eeg_ch + eog_ch + emg_ch + ecg_ch]
            logger.info(f"Parsed {filepath}: EEG={len(eeg_ch)}, EOG={len(eog_ch)}, EMG={len(emg_ch)}")
            return {
                "eeg": eeg_ch, "eog": eog_ch,
                "emg": emg_ch, "ecg": ecg_ch,
                "others": other_ch, "all": channels,
            }
        except Exception as e:
            logger.error(f"Failed to parse EDF channels: {e}")
            raise EDFProcessingError(f"Failed to parse EDF file: {str(e)}")

    def _identify_eeg_channels(self, channels):
        patterns = ["FP","F","C","P","O","T","AF","FC","CP","PO","TP","FZ","CZ","PZ","OZ","EEG"]
        result = []
        for ch in channels:
            ch_upper = ch.upper()
            if any(ch_upper.startswith(p) for p in patterns):
                result.append(ch)
            elif ch_upper in ["A1","A2","M1","M2"]:
                result.append(ch)
        return result

    def _identify_eog_channels(self, channels):
        kw = ["EOG","E1","E2","LOC","ROC"]
        return [ch for ch in channels if any(k in ch.upper() for k in kw)]

    def _identify_emg_channels(self, channels):
        # Alle spierkanalen, kin en been. Deze lijst kiest GEEN kin-kanaal --
        # ze gaat naar een telling in de uploadrespons en naar de
        # metadataregel van de losse stagerings-PDF. De kin-keuze komt uit
        # channel_select.html (dat been-labels uitsluit) en uit psgscoring.
        # MENT/KIN/SUBMENT erbij, want die kin-labels ontbraken.
        kw = ["EMG","CHIN","MENT","KIN","SUBMENT","LEG","TIBIAL"]
        return [ch for ch in channels if any(k in ch.upper() for k in kw)]

    def _identify_ecg_channels(self, channels):
        kw = ["ECG","EKG","CARDIAC"]
        return [ch for ch in channels if any(k in ch.upper() for k in kw)]

    def process_sleep_staging(self, filepath, selected_channels, output_dir):
        """Originele pipeline: hypnogram PDF + CSV + statistieken .txt."""
        try:
            edf = read_raw_signal(filepath, preload=True, verbose=False)
            eeg_channels = selected_channels.get("eeg", [])
            if not eeg_channels:
                all_channels = self.parse_channels(filepath)
                eeg_channels = all_channels["eeg"]
                if not eeg_channels:
                    raise EDFProcessingError("No EEG channels found for sleep staging")
            eeg_channel = eeg_channels[0]
            if eeg_channel not in edf.ch_names:
                raise EDFProcessingError(f"Selected EEG channel '{eeg_channel}' not found in data")
            logger.info(f"Running sleep staging with channel: {eeg_channel}")
            sls        = yasa.SleepStaging(edf, eeg_name=eeg_channel)
            hypno_pred = sls.predict()
            hypno_int  = yasa.hypno_str_to_int(hypno_pred)
            metadata   = self._extract_metadata(edf, selected_channels)
            pdf_path   = self._generate_hypnogram(hypno_int, filepath, metadata, output_dir)
            csv_path   = self._save_hypnogram_csv(hypno_int, filepath, output_dir)
            stats_path = self._save_sleep_statistics(hypno_int, filepath, output_dir)
            return {"pdf": pdf_path, "csv": csv_path, "stats": stats_path, "metadata": metadata}
        except Exception as e:
            logger.error(f"Sleep staging failed: {e}", exc_info=True)
            raise EDFProcessingError(f"Sleep staging failed: {str(e)}")

    def _extract_metadata(self, edf, selected_channels):
        info      = edf.info
        meas_date = info.get("meas_date")
        meas_date_str = meas_date.strftime("%Y-%m-%d %H:%M:%S") if meas_date else "Unknown"
        subject_info  = info.get("subject_info", {})
        parts = []
        for ch_type in ["eeg","eog","emg"]:
            chs = selected_channels.get(ch_type, [])
            if chs:
                parts.append(f"{ch_type.upper()}: {', '.join(chs)}")
        return {
            "recording_date":   meas_date_str,
            "patient_id":       subject_info.get("id", "Unknown"),
            "patient_name":     subject_info.get("his_id", "Unknown"),
            "channels_used":    "; ".join(parts) if parts else "Auto-detected",
            "duration_seconds": edf.n_times / edf.info["sfreq"],
            "sampling_rate":    edf.info["sfreq"],
        }

    def _generate_hypnogram(self, hypno_int, filepath, metadata, output_dir):
        filename    = Path(filepath).stem
        output_path = Path(output_dir) / f"{filename}_hypnogram.pdf"
        plt.figure(figsize=(11.69, 8.27))
        yasa.plot_hypnogram(hypno_int)
        title_text = (
            f"Sleep Hypnogram: {filename}\n"
            f"Recording Date: {metadata['recording_date']} | "
            f"Duration: {metadata['duration_seconds']/3600:.2f} hours\n"
            f"Channels: {metadata['channels_used']}\n"
            f"Patient ID: {metadata['patient_id']}"
        )
        plt.suptitle(title_text, fontsize=9, ha="center", va="top", y=0.98)
        plt.tight_layout(rect=[0, 0, 1, 0.92])
        plt.savefig(output_path, format="pdf", orientation="landscape", dpi=300)
        plt.close()
        logger.info(f"Generated hypnogram: {output_path}")
        return str(output_path)

    def _save_hypnogram_csv(self, hypno_int, filepath, output_dir):
        filename    = Path(filepath).stem
        output_path = Path(output_dir) / f"{filename}_hypnogram.csv"
        df = pd.DataFrame({
            "epoch":            np.arange(len(hypno_int)),
            "onset_seconds":    np.arange(len(hypno_int)) * 30,
            "stage":            hypno_int,
            "stage_label":      [yasa.hypno_int_to_str([s])[0] for s in hypno_int],
            "duration_seconds": 30,
        })
        df.to_csv(output_path, index=False)
        logger.info(f"Saved hypnogram CSV: {output_path}")
        return str(output_path)

    def _save_sleep_statistics(self, hypno_int, filepath, output_dir):
        filename    = Path(filepath).stem
        output_path = Path(output_dir) / f"{filename}_statistics.txt"
        stats = {
            "Total epochs":           len(hypno_int),
            "Total duration (hours)": len(hypno_int) * 30 / 3600,
        }
        stage_names = {-2:"Unscored",-1:"Artifact",0:"Wake",1:"N1",2:"N2",3:"N3",4:"REM"}
        for stage_int, stage_name in stage_names.items():
            count = np.sum(hypno_int == stage_int)
            if count > 0:
                duration_min = count * 30 / 60
                percentage   = (count / len(hypno_int)) * 100
                stats[f"{stage_name} (minutes)"] = f"{duration_min:.1f}"
                stats[f"{stage_name} (%)"]        = f"{percentage:.1f}%"
        with open(output_path, "w") as f:
            f.write(f"Sleep Statistics for {filename}\n")
            f.write("=" * 50 + "\n\n")
            for key, value in stats.items():
                f.write(f"{key}: {value}\n")
        logger.info(f"Saved statistics: {output_path}")
        return str(output_path)


# ═══════════════════════════════════════════════════════════════
# JINJA2 FILTERS
# ═══════════════════════════════════════════════════════════════

@app.template_filter("channel_type_badge")
def channel_type_badge(ch_name: str) -> str:
    ch = ch_name.upper()
    if any(x in ch for x in ["EOG","LOC","ROC","E1","E2"]):
        return '<span class="badge bg-warning text-dark">EOG</span>'
    if any(x in ch for x in ["EMG","CHIN","LEG","TIBIAL"]):
        return '<span class="badge bg-danger">EMG</span>'
    if any(x in ch for x in ["EEG","C3","C4","F3","F4","O1","O2","FZ","CZ","PZ"]):
        return '<span class="badge bg-primary">EEG</span>'
    if any(x in ch for x in ["ECG","EKG","CARDIAC"]):
        return '<span class="badge bg-success">ECG</span>'
    if any(x in ch for x in ["FLOW","NASAL","THERM"]):
        return '<span class="badge bg-info text-dark">RESP</span>'
    if any(x in ch for x in ["SPO2","SAO2"]):
        return '<span class="badge bg-success">SpO2</span>'
    return '<span class="badge bg-secondary">?</span>'


@app.template_filter("fmt_index")
def _fmt_index_filter(value, decimals=1):
    """Streepje voor een ontbrekend getal, 0.0 voor een gemeten nul."""
    return fmt_index(value, decimals)


@app.template_filter("duration_fmt")
def duration_fmt(minutes):
    try:
        m = int(float(minutes))
        return f"{m // 60}h {m % 60}m"
    except (TypeError, ValueError):
        return "—"


app.jinja_env.globals["now"] = datetime.utcnow


def _report_ver(job_id):
    """Cache-buster for report download links: the mtime of the job's
    results.json. Appended as ?v=<int> to the /pdf and /excel links so a
    re-analysis (which rewrites results.json, same job_id → same base URL)
    yields a NEW url the browser has not cached. Without this, Firefox served
    a stale attachment from before the analysis (e.g. a Cheyne-Stokes report
    with the old RDI=0). Complements the no-cache headers on the response."""
    try:
        p = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_results.json")
        return int(os.path.getmtime(p))
    except OSError:
        return 0


app.jinja_env.globals["report_ver"] = _report_ver

# ── i18n (meertalig NL/FR/EN) ──
from functools import wraps

from i18n import DEFAULT_LANG, LANG_FLAGS, LANG_NAMES, SUPPORTED_LANGS, get_translation
from signal_io import (
    is_signal_file,
    read_raw_signal,
    signal_extension,
)


def requires_role(*roles):
    """Decoreer routes: @requires_role("admin") of @requires_role("admin","site")."""
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for("login"))
            if current_user.role not in roles:
                flash(get_translation("insufficient_rights",
                                      session.get("lang", "en")), "danger")
                return redirect(url_for("upload_file"))
            return f(*args, **kwargs)
        return decorated
    return decorator


@app.context_processor
def inject_i18n():
    """Injecteer vertaalfunctie en taalinfo in elke template.

    v0.8.11: LEEST session["lang"], schrijft er NOOIT naar.
    Schrijven naar session op elke request veroorzaakte Set-Cookie headers
    op elke response → redirect loops met Nginx proxy.
    """
    # Bepaal taal: session (gezet bij login) → user.language → default
    lang = session.get("lang", None)
    if not lang:
        try:
            if current_user.is_authenticated and current_user.language:
                lang = current_user.language
        except Exception:
            pass
    if not lang or lang not in SUPPORTED_LANGS:
        lang = DEFAULT_LANG

    def t(key):
        return get_translation(key, lang)

    _site = None
    try:
        if current_user.is_authenticated:
            _site = current_user.site
    except Exception:
        pass

    return {
        "t":            t,
        "LANGS":        LANG_NAMES,
        "LANG_FLAGS":   LANG_FLAGS,
        "current_lang": lang,
        "SUPPORTED_LANGS": SUPPORTED_LANGS,
        "current_site": _site,
        "APP_VERSION":  APP_VERSION,
        "PSGSCORING_VERSION": PSGSCORING_VERSION,
        # v0.38.9: applicatiestandaard-profiel (config), terugval van de dropdown
        "DEFAULT_PROFILE": app.config.get("DEFAULT_SCORING_PROFILE", "aasm_v3_rec"),
        # De uploadpagina's kenden hun eigen, hardgecodeerde grens (500 MB in
        # upload.html) die los stond van MAX_CONTENT_LENGTH. Twee getallen die
        # hetzelfde horen te zijn maar apart onderhouden worden, lopen uiteen --
        # en dan weigert de browser een bestand dat de server had aangenomen,
        # of andersom. Eén bron.
        "MAX_UPLOAD_MB": app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024),
    }


@app.before_request
def _ensure_permanent_session():
    # v0.8.11: alleen zetten als nog niet permanent (voorkomt onnodige Set-Cookie)
    if not session.get("_fresh_set"):
        session.permanent = True
        session["_fresh_set"] = True


@app.route("/lang/<lang_code>")
def set_language(lang_code):
    """Wissel taal, sla op in session + DB, ga terug naar vorige pagina."""
    if lang_code in SUPPORTED_LANGS:
        session["lang"] = lang_code
        session.modified = True
        # v0.8.11: ook opslaan in user-profiel
        try:
            if current_user.is_authenticated:
                current_user.language = lang_code
                db.session.commit()
        except Exception:
            pass
    ref = request.referrer
    if ref and "/lang/" in ref:
        ref = None
    return redirect(ref or url_for("login"))


def _on_landing_host() -> bool:
    """True als dit verzoek een host uit LANDING_HOSTS bedient (poort genegeerd)."""
    host = (request.host or "").split(":")[0].lower()
    return host in LANDING_HOSTS


def _safe_next(target) -> str | None:
    """Alleen interne paden als `next`: begint met één "/", geen schema of host.

    "//evil.example" is een protocol-relatieve URL en "/\\evil" wordt door
    browsers ook als host gelezen -- beide vallen af. De oude code volgde
    `next` ongecontroleerd (open redirect na login).
    """
    if not target or not isinstance(target, str):
        return None
    if not target.startswith("/") or target.startswith("//") or target.startswith("/\\"):
        return None
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc:
        return None
    return target


# ═══════════════════════════════════════════════════════════════
# HULPFUNCTIES
# ═══════════════════════════════════════════════════════════════

def _json_serializer(obj):
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, pd.Timestamp):
        return obj.isoformat()
    return str(obj)


def _load_results(job_id: str) -> dict:
    result_file = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_results.json")
    if not os.path.exists(result_file):
        abort(404, description="Resultaten niet gevonden.")
    with open(result_file) as f:
        return json.load(f)


# ═══════════════════════════════════════════════════════════════
# v0.8.11: MULTI-SITE TOEGANGSCONTROLE
# ═══════════════════════════════════════════════════════════════

def _job_access_strict() -> bool:
    """
    Fail closed of niet.

    "0" (default tijdens de overgang): een job zónder Job-rij valt terug op
    de oude JSON-lezing en logt 'job access fallback'. Zodra die
    waarschuwingen wegblijven — d.w.z. de backfill heeft alles te pakken —
    mag dit op "1": geen rij = 404.
    """
    return str(_cfg("JOB_ACCESS_STRICT", "0")).lower() in ("1", "true", "yes", "on")


def _get_job(job_id: str):
    """De Job-rij, of None. Autorisatiebron sinds de job-registry bestaat."""
    try:
        return Job.query.filter_by(job_id=job_id).first()
    except Exception as e:
        logger.error("Job-lookup mislukt voor %s: %s", job_id, e)
        return None


def _get_job_site_id(job_id: str) -> int | None:
    """
    site_id van een job — eerst uit de Job-tabel, anders uit de JSON.

    Blijft bestaan voor logging en voor de overgangsfallback.
    """
    row = _get_job(job_id)
    if row is not None and row.site_id is not None:
        return row.site_id
    return _get_job_site_id_from_disk(job_id)


def _get_job_site_id_from_disk(job_id: str) -> int | None:
    """Legacy: site_id uit results.json of config.json."""
    upload_folder = app.config["UPLOAD_FOLDER"]
    for suffix in ("_results.json", "_config.json"):
        path = os.path.join(upload_folder, f"{job_id}{suffix}")
        if os.path.exists(path):
            try:
                with open(path) as f:
                    data = json.load(f)
                sid = data.get("site_id")
                if sid is not None:
                    return int(sid)
            except Exception as e:
                logger.warning("Kon %s niet lezen voor site_id: %s", path, e)
    return None


def _access_allowed(owner_username, site_id) -> bool:
    """
    De toegangsregel, op losse velden zodat DB-rij en JSON-fallback
    exact dezelfde semantiek gebruiken.

      admin                                  → toegang
      eigenaar                               → toegang
      zelfde site (site_id niet None)        → toegang
      anders                                 → geen toegang
    """
    if not current_user.is_authenticated:
        return False
    if current_user.role == "admin":
        return True
    if owner_username and owner_username == current_user.username:
        return True
    if (site_id is not None
            and current_user.site_id is not None
            and int(site_id) == current_user.site_id):
        return True
    return False


def _job_owner_from_disk(job_id: str):
    """(eigenaar, site_id) uit de JSON-bestanden van een studie; (None, None) als die er niet zijn."""
    upload_folder = app.config["UPLOAD_FOLDER"]
    owner, site_id = None, None
    for suffix in ("_results.json", "_config.json"):
        path = os.path.join(upload_folder, f"{job_id}{suffix}")
        if not os.path.exists(path):
            continue
        try:
            with open(path) as f:
                data = json.load(f)
        except Exception as e:
            logger.warning("Kon %s niet lezen voor toegangscontrole: %s", path, e)
            continue
        if owner is None:
            owner = data.get("owner_username") or None
        if site_id is None:
            site_id = data.get("site_id")
    return owner, site_id


def _check_job_access_from_disk(job_id: str) -> bool:
    """Overgangsfallback: dezelfde regel, maar op de JSON-bestanden."""
    return _access_allowed(*_job_owner_from_disk(job_id))


def _check_job_access(job_id: str) -> bool:
    """
    Controleer of current_user toegang heeft tot job_id.

    Sinds de job-registry is de Job-tabel de bron. Bestaat er geen rij, dan
    hangt het van JOB_ACCESS_STRICT af: strict → geweigerd (de aanroeper
    maakt er 404 van), anders de JSON-fallback met een waarschuwing.
    """
    if not current_user.is_authenticated:
        return False

    row = _get_job(job_id)
    if row is not None:
        return _access_allowed(row.owner_username, row.site_id)

    if _job_access_strict():
        return False

    logger.warning(
        "job access fallback: geen Job-rij voor %s (user %s) — "
        "draai de backfill; met JOB_ACCESS_STRICT=1 zou dit 404 zijn",
        job_id, getattr(current_user, "username", "?"),
    )
    return _check_job_access_from_disk(job_id)


def _require_job_access(job_id: str):
    """
    Abort als current_user geen toegang heeft tot job_id.

    404 (niet 403) wanneer de job onbekend is in strict-modus: het bestaan
    van een job_id is zelf al informatie.
    """
    if not current_user.is_authenticated:
        abort(403, description="Geen toegang tot deze studie.")

    if _get_job(job_id) is None and _job_access_strict():
        logger.warning("Onbekende job %s opgevraagd door %s (strict)",
                       job_id, current_user.username)
        abort(404, description="Studie niet gevonden.")

    if not _check_job_access(job_id):
        logger.warning("Toegang geweigerd: %s probeert job %s te openen (site %s vs %s)",
                       current_user.username, job_id,
                       current_user.site_id, _get_job_site_id(job_id))
        abort(403, description="Geen toegang tot deze studie.")


def job_access_required(view):
    """
    Toegangscontrole voor elke route met een <job_id>.

    Volgorde: @app.route → @login_required → @job_access_required.
    `_job_access` markeert de view voor de meta-test die bewaakt dat er geen
    onbeschermde job-route bijkomt.
    """
    @wraps(view)
    def wrapper(*args, **kwargs):
        job_id = kwargs.get("job_id")
        if job_id is None:
            abort(400)
        _require_job_access(job_id)
        return view(*args, **kwargs)
    wrapper._job_access = True
    return wrapper


# ═══════════════════════════════════════════════════════════════
# v0.12.0: ARCHIVERING + BULK-ONDERHOUD
# ═══════════════════════════════════════════════════════════════

def _archive_marker_path(job_id: str) -> str:
    """Pad naar het archief-markerbestand voor een job."""
    return os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}.archived")


_JOB_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")


def _is_archived(job_id: str) -> bool:
    """True als de studie gearchiveerd is (markerbestand aanwezig)."""
    return os.path.exists(_archive_marker_path(job_id))


def _can_modify_job(job_id: str) -> bool:
    """
    True als current_user deze studie mag wijzigen (delete/archive).
      admin → altijd
      site  → studies van eigen site, of eigenaar
      user  → alleen eigenaar
    Gemodelleerd op de bestaande inline-check in delete_study.
    """
    if not current_user.is_authenticated:
        return False
    if current_user.is_admin:
        return True
    result_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_results.json")
    data = {}
    if os.path.exists(result_path):
        try:
            with open(result_path) as f:
                data = json.load(f)
        except Exception:
            data = {}
    # Alleen de eigenaar. `patient_info.scorer` telde tot 0.40.2 mee, maar dat is een vrij
    # tekstveld dat iedereen met inzage via het verslagformulier kan invullen: een collega kon
    # zichzelf als scorer zetten en daarna de studie van een ander verwijderen.
    owner   = data.get("owner_username", "")
    site_id = data.get("site_id")
    # De Job-tabel is de bron (zoals voor de leestoegang); het JSON-bestand is de terugval
    # voor studies van vóór de tabel. Zo geeft een results.json die een andere eigenaar noemt
    # geen wisrecht.
    _rij = _get_job(job_id)
    if _rij is not None and (_rij.owner_id is not None or _rij.owner_username):
        owner, site_id = _rij.owner_username or "", _rij.site_id
    if current_user.username and current_user.username == owner:
        return True
    if (current_user.role == "site"
            and site_id is not None
            and current_user.site_id is not None
            and int(site_id) == current_user.site_id):
        return True
    return False


def _delete_job_files(job_id: str) -> tuple[int, list[str]]:
    """
    Verwijder alle bestanden van een job uit upload- + processed-map,
    plus conclusie-bestand, archief-marker en Redis-cache.
    Geen permissiecheck hier — caller MOET die uitvoeren.
    Retourneert (aantal_verwijderd, lijst_fouten).
    """
    import glob as _glob
    # Vorm van het id hier afdwingen, niet alleen bij de aanroepers: deze functie zoekt met
    # een jokerteken, en een leeg of kort id zou de halve uploadmap meenemen.
    if not _JOB_ID_RE.fullmatch(job_id or ""):
        raise ValueError(f"ongeldig job-id: {job_id!r}")
    upload_folder    = app.config["UPLOAD_FOLDER"]
    processed_folder = app.config.get("PROCESSED_FOLDER", upload_folder)

    # De opname zelf heet niet naar de job en viel tot 0.40.5 buiten het zoekpatroon:
    # "verwijderen" liet de signalen en de EDF-kop van de patiënt staan.
    bron = _deletable_source(job_id, upload_folder)

    files = []
    for folder in set([upload_folder, processed_folder]):
        # `{job_id}_*`, niet `{job_id}*`: anders gaat een studie mee waarvan het id met
        # hetzelfde begint.
        files.extend(_glob.glob(os.path.join(folder, f"{_glob.escape(job_id)}_*")))
    for extra in (_archive_marker_path(job_id),
                  os.path.join(upload_folder, "logos", f"{job_id}_logo.png"),
                  os.path.join(upload_folder, "logos", f"{job_id}_logo.jpg")):
        if os.path.exists(extra):
            files.append(extra)
    if bron:
        files.append(bron)

    deleted, errors_list = 0, []
    for f in set(files):
        try:
            os.remove(f)
            deleted += 1
        except Exception as e:
            logger.error("Kan %s niet verwijderen: %s", f, e)
            errors_list.append(str(e))

    # EDF-viewer cache vrijgeven
    try:
        from edf_api import clear_cache
        clear_cache(job_id)
    except Exception:
        pass
    # Redis-sleutels opschonen
    try:
        for key_suffix in ["_filepath", "_config", "_progress", "_orig_file_id", "_rq_id"]:
            redis_conn.delete(f"{job_id}{key_suffix}")
    except Exception:
        pass
    # De Job-rij hoort bij de studie. Blijven de bestanden deels staan, dan blijft ook de rij:
    # zonder rij zou niemand behalve de beheerder er nog bij kunnen om het opnieuw te proberen.
    if not errors_list:
        try:
            Job.query.filter_by(job_id=job_id).delete()
            db.session.commit()
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            logger.error("Job-rij %s niet verwijderd: %s", job_id, e)

    return deleted, errors_list


def _deletable_source(job_id: str, upload_folder: str) -> str | None:
    """De opname van deze job, als ze gewist mag worden.

    Alleen een bestand binnen de uploadmap, en alleen als geen andere studie ernaar verwijst
    (twee jobs kunnen uit dezelfde upload ontstaan).
    """
    import glob as _glob
    cfg_path = os.path.join(upload_folder, f"{job_id}_config.json")
    try:
        with open(cfg_path) as f:
            pad = (json.load(f) or {}).get("edf_path")
    except Exception:  # noqa: BLE001 — geen config, geen bron om te wissen
        return None
    if not pad:
        return None
    basis = os.path.realpath(upload_folder)
    echt  = os.path.realpath(pad)
    if not echt.startswith(basis + os.sep) or not os.path.isfile(echt):
        return None
    for ander in _glob.glob(os.path.join(upload_folder, "*_config.json")):
        if os.path.abspath(ander) == os.path.abspath(cfg_path):
            continue
        try:
            with open(ander) as f:
                ander_pad = (json.load(f) or {}).get("edf_path")
        except Exception:  # noqa: BLE001 — onleesbaar: voorzichtig zijn en de opname laten staan
            return None
        if ander_pad and os.path.realpath(ander_pad) == echt:
            return None
    return echt


def _looks_like_werkzeug_hash(value: str) -> bool:
    if not value:
        return False
    return value.startswith(("pbkdf2:","scrypt:","argon2:"))


def _sqlite_columns(table_name: str) -> list:
    try:
        with db.engine.connect() as conn:
            rows = conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
            return [r[1] for r in rows]
    except Exception:
        return []


# ═══════════════════════════════════════════════════════════════
# AUTH ROUTES  — volledig origineel bewaard
# ═══════════════════════════════════════════════════════════════

@app.route("/login", methods=["GET","POST"])
@limiter.limit("5 per minute")
def login():
    # v0.11.0: bookmarks to /login redirect to / where the embedded login lives.
    # Authenticated users still go straight to the app.
    if request.method == "GET":
        if current_user.is_authenticated:
            return redirect(url_for("analyse"))
        # v0.38.7: op de landing-hosts toont "/" geen loginformulier meer,
        # dus krijgt /login daar zijn eigen pagina (login.html post naar de
        # huidige URL, zodat ?next= van @login_required bewaard blijft).
        if _on_landing_host():
            return render_template("login.html")
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not username or not password:
            flash(get_translation("login_failed", session.get("lang", "en")), "danger")
            return redirect(url_for("login"))
        user = User.query.filter_by(username=username).first()
        if user and check_password_hash(user.password, password):
            login_user(user, remember=True)
            session.permanent = True
            # v0.8.11 FIX: taal uit USER DATABASE, niet uit formulier
            # Het login-formulier heeft geen lang_select veld.
            # De user.language is gezet via admin user management.
            user_lang = getattr(user, "language", None) or "en"
            if user_lang not in SUPPORTED_LANGS:
                user_lang = "en"
            session["lang"] = user_lang
            session.modified = True
            flash(get_translation("login_success", user_lang), "success")
            next_page = _safe_next(request.args.get("next"))
            if next_page:
                return redirect(next_page)
            return redirect(url_for("analyse"))
        logger.warning(f"Failed login for {username} from {request.remote_addr}")
        flash(get_translation("login_failed", session.get("lang", "en")), "danger")
        return redirect(url_for("index"))
    # Should not reach here, but keep a safe fallback.
    return redirect(url_for("index"))


@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash(get_translation("logged_out", session.get("lang","en")), "info")
    return redirect(url_for("index"))


@app.route("/register", methods=["GET","POST"])
@login_required
def register():
    if current_user.username != "admin":
        flash(get_translation("admin_only", session.get("lang","en")), "danger")
        return redirect(url_for("upload_file"))
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        if not username or not password:
            flash(get_translation("all_fields_required", session.get("lang","en")), "danger")
            return redirect(url_for("register"))
        is_valid, message = validate_password_strength(password)
        if not is_valid:
            flash(message, "danger")
            return redirect(url_for("register"))
        if User.query.filter_by(username=username).first():
            flash(get_translation("username_exists", session.get("lang","en")), "danger")
            return redirect(url_for("register"))
        hashed = generate_password_hash(password, method="pbkdf2:sha256", salt_length=16)
        db.session.add(User(username=username, password=hashed))
        db.session.commit()
        logger.info(f"New user registered: {username}")
        flash(get_translation("user_created", session.get("lang","en")), "success")
        return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/change_password", methods=["GET","POST"])
@login_required
def change_password():
    if request.method == "POST":
        current_password = request.form.get("current_password")
        new_password     = request.form.get("new_password")
        confirm_password = request.form.get("confirm_password")
        if not all([current_password, new_password, confirm_password]):
            flash(get_translation("all_fields_required", session.get("lang","en")), "danger")
            return redirect(url_for("change_password"))
        if not check_password_hash(current_user.password, current_password):
            flash(get_translation("wrong_password", session.get("lang","en")), "danger")
            return redirect(url_for("change_password"))
        if new_password != confirm_password:
            flash(get_translation("password_mismatch", session.get("lang","en")), "danger")
            return redirect(url_for("change_password"))
        is_valid, message = validate_password_strength(new_password)
        if not is_valid:
            flash(message, "danger")
            return redirect(url_for("change_password"))
        current_user.password = generate_password_hash(
            new_password, method="pbkdf2:sha256", salt_length=16)
        db.session.commit()
        flash(get_translation("password_changed", session.get("lang","en")), "success")
        return redirect(url_for("upload_file"))
    return render_template("change_password.html")


# ═══════════════════════════════════════════════════════════════
# ADMIN — GEBRUIKERSBEHEER  (v9.1)
# ═══════════════════════════════════════════════════════════════

def _is_admin():
    return current_user.is_authenticated and current_user.role == "admin"


@app.route("/admin/users")
@login_required
@requires_role("admin", "site")
def admin_users():
    # v0.8.11 FIX: site-managers zien enkel hun eigen site-users
    if current_user.role == "admin":
        users = User.query.order_by(User.id).all()
        sites = Site.query.order_by(Site.name).all()
    else:
        # Site-manager: alleen users van eigen site
        users = User.query.filter_by(site_id=current_user.site_id).order_by(User.id).all()
        sites = [current_user.site] if current_user.site else []
    return render_template("admin_users.html", users=users, sites=sites,
                           profile_choices=available_profile_choices())


@app.route("/admin/users/add", methods=["POST"])
@login_required
@requires_role("admin", "site")
def admin_add_user():
    username = request.form.get("new_username", "").strip()
    password = request.form.get("new_password", "").strip()
    role     = request.form.get("new_role",     "user").strip()
    site_id  = request.form.get("new_site_id",  "").strip() or None
    lang     = request.form.get("new_lang",     "en").strip()

    # Site-managers kunnen enkel 'user' aanmaken voor hun eigen site
    if current_user.role == "site":
        role    = "user"
        site_id = str(current_user.site_id) if current_user.site_id else None

    if role not in ("admin", "site", "user"):
        role = "user"
    if lang not in SUPPORTED_LANGS:
        lang = "en"
    if role == "site" and not site_id:
        flash(get_translation("site_role_needs_site", session.get("lang", "en")), "danger")
        return redirect(url_for("admin_users"))

    if not username or not password:
        flash(get_translation("all_fields_required", session.get("lang","en")), "danger")
        return redirect(url_for("admin_users"))
    is_valid, message = validate_password_strength(password)
    if not is_valid:
        flash(message, "danger")
        return redirect(url_for("admin_users"))
    if User.query.filter_by(username=username).first():
        flash(f"{username}: " + get_translation("user_exists", session.get("lang","en")), "danger")
        return redirect(url_for("admin_users"))
    hashed = generate_password_hash(password, method="pbkdf2:sha256", salt_length=16)
    db.session.add(User(
        username=username, password=hashed,
        role=role, site_id=int(site_id) if site_id else None, language=lang))
    db.session.commit()
    logger.info(f"Admin created user: {username} (role={role}, site={site_id})")
    flash(f"{username}: " + get_translation("user_created", session.get("lang","en")), "success")
    return redirect(url_for("admin_users"))


def _site_manager_may_manage(user) -> bool:
    """Mag current_user (rol admin of site) dit account beheren?

    Een sitebeheerder beheert alleen gewone gebruikers van de eigen site. Tot 0.40.5 was de
    enige toets `user.site_id != current_user.site_id`: een sitebeheerder kon zo het wachtwoord
    van een beheerder op dezelfde site resetten, en een sitebeheerder zonder site
    (`None == None`) dat van het hoofdaccount.
    """
    if current_user.role == "admin":
        return True
    return (current_user.role == "site"
            and current_user.site_id is not None
            and user.role == "user"
            and user.site_id == current_user.site_id)


@app.route("/admin/users/<int:user_id>/reset", methods=["POST"])
@login_required
@requires_role("admin", "site")
def admin_reset_password(user_id):
    user = User.query.get_or_404(user_id)
    if not _site_manager_may_manage(user):
        abort(403)
    new_pw = request.form.get("reset_password", "").strip()
    if not new_pw:
        flash(get_translation("all_fields_required", session.get("lang","en")), "danger")
        return redirect(url_for("admin_users"))
    is_valid, message = validate_password_strength(new_pw)
    if not is_valid:
        flash(message, "danger")
        return redirect(url_for("admin_users"))
    user.password = generate_password_hash(new_pw, method="pbkdf2:sha256", salt_length=16)
    db.session.commit()
    logger.info(f"Admin reset password for: {user.username}")
    flash(f"{user.username}: " + get_translation("password_changed", session.get("lang","en")), "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@login_required
@requires_role("admin", "site")
def admin_delete_user(user_id):
    user = User.query.get_or_404(user_id)
    if user.username == "admin":
        flash(get_translation("admin_cannot_delete", session.get("lang","en")), "danger")
        return redirect(url_for("admin_users"))
    if not _site_manager_may_manage(user):
        abort(403)
    logger.info(f"Admin deleted user: {user.username}")
    db.session.delete(user)
    db.session.commit()
    flash(f"{user.username}: " + get_translation("user_deleted", session.get("lang","en")), "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:user_id>/role", methods=["POST"])
@login_required
@requires_role("admin")
def admin_set_role(user_id):
    user = User.query.get_or_404(user_id)
    if user.username == "admin":
        flash(get_translation("admin_role_fixed", session.get("lang","en")), "danger")
        return redirect(url_for("admin_users"))
    new_role = request.form.get("role", "user").strip()
    if new_role not in ("admin", "site", "user"):
        flash(get_translation("invalid_role", session.get("lang","en")), "danger")
        return redirect(url_for("admin_users"))
    site_id  = request.form.get("site_id", "").strip() or None
    lang     = request.form.get("language", "en").strip()
    # Een sitebeheerder zonder site beheert niets, en `None == None` gaf hem ooit iedereen.
    if new_role == "site" and not site_id:
        flash(get_translation("site_role_needs_site", session.get("lang", "en")), "danger")
        return redirect(url_for("admin_users"))
    user.role    = new_role
    user.site_id = int(site_id) if site_id else None
    user.language= lang if lang in SUPPORTED_LANGS else "en"
    db.session.commit()
    logger.info(f"Admin updated {user.username}: role={new_role}, site={site_id}")
    flash(f"{user.username}: " + get_translation("user_updated", session.get("lang","en")), "success")
    return redirect(url_for("admin_users"))


def available_profile_choices():
    """(naam, weergavenaam) voor elk profiel dat een gebruiker mag krijgen.

    Uit de psgscoring-registry, zodat een nieuw profiel vanzelf verschijnt en
    een verdwenen profiel vanzelf uit de keuzelijst valt. De reproductie- en
    legacy-profielen blijven eruit: `mesa_shhs` en `chicago_1999` bestaan om
    gepubliceerde cijfers te reproduceren, niet om patiënten mee te scoren.
    """
    try:
        from psgscoring.profiles import PROFILES
        return [(n, p.display_name) for n, p in PROFILES.items()
                if p.family in ("clinical", "exploratory")]
    except Exception as e:  # noqa: BLE001 — de pagina mag hier niet op vallen
        logger.warning("Profiellijst niet op te halen: %s", e)
        return []


@app.route("/admin/users/<int:user_id>/profile", methods=["POST"])
@login_required
@requires_role("admin", "site")
def admin_set_default_profile(user_id):
    """Stel het voorgeselecteerde scoringsprofiel van één gebruiker in.

    Aanleiding: de slaaptechnici testen profielen naast elkaar. Zonder dit
    moet ieder van hen bij elke opname dezelfde dropdown opnieuw goed zetten,
    en één vergeten klik maakt een vergelijking stil ongeldig.

    Leeg = de applicatiestandaard, en dat blijft het gedrag voor iedereen die
    niets ingesteld heeft.
    """
    user = User.query.get_or_404(user_id)
    # Site-managers mogen enkel hun eigen site-users aanpassen — zelfde regel
    # als bij wachtwoord resetten en verwijderen.
    if current_user.role == "site" and user.site_id != current_user.site_id:
        abort(403)

    choice = (request.form.get("default_profile") or "").strip()
    valid = {n for n, _ in available_profile_choices()}
    if choice and choice not in valid:
        flash(get_translation("profile_invalid", session.get("lang", "en")), "danger")
        return redirect(url_for("admin_users"))

    user.default_profile = choice or None
    db.session.commit()
    logger.info("Admin zette default-profiel van %s op %s",
                user.username, choice or "(applicatiestandaard)")
    flash(f"{user.username}: " + get_translation("profile_saved",
                                                 session.get("lang", "en")), "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/sites/<int:site_id>/study-profile-set", methods=["POST"])
@login_required
@requires_role("admin", "site")
def admin_set_study_profile_set(site_id):
    """Leg de studieprofiel-set van één site vast.

    Wat dit bepaalt: welk profiel het HOOFDRESULTAAT draagt (kop-AHI, severity,
    besluittekst) en welke profielen daarnaast in de profielmatrix van het
    rapport komen. Leeg = huidig gedrag: geen matrix, en het klinische rapport
    blijft precies zoals het was.

    De validatie weigert liever dan stil te corrigeren. Een studie die denkt op
    `mesa_shhs` te draaien moet dat te horen krijgen, niet ongemerkt een ander
    profiel toegewezen krijgen — vandaar dat `validate_study_set` de fouten
    teruggeeft en deze route ze alle vier laat zien in plaats van de eerste.
    """
    import json as _json

    from profile_matrix import validate_study_set

    site = Site.query.get_or_404(site_id)
    if current_user.role == "site" and site.id != current_user.site_id:
        abort(403)

    if (request.form.get("clear") or "").strip():
        site.study_profile_set = None
        db.session.commit()
        logger.info("Studieprofiel-set van site %s gewist", site.name)
        flash(get_translation("study_set_cleared", session.get("lang", "en")),
              "success")
        return redirect(url_for("admin_sites"))

    raw_profiles = (request.form.get("comparison_profiles") or "").strip()
    cfg = {
        "primary_profile": (request.form.get("primary_profile") or "").strip() or None,
        "comparison_group": (request.form.get("comparison_group") or "").strip() or None,
        "comparison_profiles": ([x.strip() for x in raw_profiles.split(",") if x.strip()]
                                or None),
        "include_experimental": bool(request.form.get("include_experimental")),
    }
    resolved, errors = validate_study_set(cfg)
    if errors:
        for e in errors:
            flash(e, "danger")
        return redirect(url_for("admin_sites"))

    site.study_profile_set = _json.dumps(resolved)
    db.session.commit()
    logger.info("Studieprofiel-set van site %s: primair=%s, vergelijking=%s, "
                "experimenteel=%s", site.name, resolved["primary_profile"],
                resolved["comparison_profiles"], resolved["include_experimental"])
    flash(get_translation("study_set_saved", session.get("lang", "en")), "success")
    return redirect(url_for("admin_sites"))


# ── Sitebeheer ──────────────────────────────────────────────────

@app.route("/admin/sites")
@login_required
@requires_role("admin")
def admin_sites():
    sites = Site.query.order_by(Site.name).all()
    return render_template("admin_sites.html", sites=sites)


@app.route("/admin/sites/add", methods=["POST"])
@login_required
@requires_role("admin")
def admin_add_site():
    name = request.form.get("name", "").strip()
    if not name:
        flash(get_translation("site_name_required", session.get("lang","en")), "danger")
        return redirect(url_for("admin_sites"))
    lang = request.form.get("language", "en")
    if lang not in SUPPORTED_LANGS:
        lang = "en"
    site = Site(
        name=name,
        address  =request.form.get("address",   "").strip(),
        phone    =request.form.get("phone",     "").strip(),
        email    =request.form.get("email",     "").strip(),
        logo_path=request.form.get("logo_path", "").strip(),
        url      =request.form.get("url",       "").strip(),
        language =lang,
    )
    db.session.add(site)
    db.session.commit()
    flash(f"{name}: " + get_translation("site_created", session.get("lang","en")), "success")
    return redirect(url_for("admin_sites"))


@app.route("/admin/sites/<int:site_id>/edit", methods=["POST"])
@login_required
@requires_role("admin")
def admin_edit_site(site_id):
    site = Site.query.get_or_404(site_id)
    site.name     = request.form.get("name",      site.name).strip()
    site.address  = request.form.get("address",   "").strip()
    site.phone    = request.form.get("phone",     "").strip()
    site.email    = request.form.get("email",     "").strip()
    site.logo_path= request.form.get("logo_path", "").strip()
    site.url      = request.form.get("url",       "").strip()
    lang = request.form.get("language", "en")
    site.language = lang if lang in SUPPORTED_LANGS else "en"
    db.session.commit()
    flash(f"{site.name}: " + get_translation("site_updated", session.get("lang","en")), "success")
    return redirect(url_for("admin_sites"))


@app.route("/admin/sites/<int:site_id>/delete", methods=["POST"])
@login_required
@requires_role("admin")
def admin_delete_site(site_id):
    site = Site.query.get_or_404(site_id)
    if site.users:
        flash(f"{site.name}: " + get_translation("site_has_users", session.get("lang","en")), "danger")
        return redirect(url_for("admin_sites"))
    name = site.name
    db.session.delete(site)
    db.session.commit()
    flash(f"{name}: " + get_translation("site_deleted", session.get("lang","en")), "success")
    return redirect(url_for("admin_sites"))


# ═══════════════════════════════════════════════════════════════
# UPLOAD ROUTES — origineel bewaard
# ═══════════════════════════════════════════════════════════════

@app.route("/about")
def about():
    """Publieke landingspagina — geen login vereist."""
    return render_template("frontpage.html")


@app.route("/disclaimer")
def disclaimer_page():
    """Medical & clinical disclaimer — publiek toegankelijk."""
    return render_template("disclaimer.html")


def _render_landing():
    """De tegelpagina van slaapkliniek.be (v0.38.7)."""
    return render_template(
        "landing.html",
        verwijzers_url=VERWIJZERS_URL,
        site_cfg=config.get("site", {}) if isinstance(config.get("site"), dict) else {},
    )


@app.route("/")
def index():
    # Ingelogd: rechtstreeks de app in, geen extra klik (v0.38.7).
    # Niet ingelogd: op de landing-hosts de tegelpagina; elders (sleepai.be)
    # zoals sinds v0.11.0 de productpagina met ingebedde login.
    if current_user.is_authenticated:
        return redirect(url_for("analyse"))
    if _on_landing_host():
        return _render_landing()
    return render_template("frontpage.html")


@app.route("/analyse")
@login_required
def analyse():
    """Canonieke startpagina van de analyse-app (v0.38.7).

    Zelfde rolverdeling als de oude index: admin/site naar het dashboard,
    gewone gebruikers naar de upload. /upload blijft bestaan als alias.
    """
    if current_user.role in ("admin", "site"):
        return redirect(url_for("dashboard"))
    return render_template("upload.html")


@app.route("/start")
def start():
    """De landingspagina expliciet, ook ingelogd en op elke host (v0.38.7)."""
    return _render_landing()


@app.route("/upload", methods=["GET"])
@login_required
def upload_file():
    return render_template("upload.html")


@app.route("/upload_chunks", methods=["POST"])
@limiter.exempt
@login_required
@csrf.exempt
def upload_chunks():
    """Chunked EDF-upload — origineel volledig bewaard."""
    try:
        file_id = request.form.get("file_id")
        if not file_id:
            return jsonify({"success": False, "error": "Missing file_id"}), 400
        try:
            chunk_index  = int(request.form.get("chunk_index", 0))
            total_chunks = int(request.form.get("total_chunks", 1))
        except (ValueError, TypeError):
            return jsonify({"success": False, "error": "Invalid chunk parameters"}), 400

        original_filename = request.form.get("original_filename", "uploaded.edf")
        if "edf_file" not in request.files:
            return jsonify({"success": False, "error": "No file provided"}), 400
        chunk_file = request.files["edf_file"]
        if not chunk_file or chunk_file.filename == "":
            return jsonify({"success": False, "error": "Empty file"}), 400

        handler = FileUploadHandler(app.config["UPLOAD_FOLDER"], redis_conn,
                                    owner_id=current_user.id)

        try:
            handler.validate_chunk_params(file_id, chunk_index, total_chunks, original_filename)
        except UploadError as e:
            return jsonify({"success": False, "error": str(e)}), 400

        try:
            final_filename = handler.sanitize_filename(original_filename)
        except UploadError as e:
            return jsonify({"success": False, "error": str(e)}), 400

        try:
            handler.save_chunk(file_id, chunk_index, chunk_file)
        except UploadError as e:
            return jsonify({"success": False, "error": str(e)}), 500

        progress = int(((chunk_index + 1) / total_chunks) * 50)
        handler.update_progress(file_id, progress)

        if chunk_index + 1 == total_chunks:
            try:
                filepath = handler.assemble_file(file_id, total_chunks, final_filename)
                handler.mark_completed(file_id, filepath, original_name=final_filename)
                return jsonify({
                    "success":  True,
                    "progress": 100,
                    "message":  "File assembled successfully",
                })
            except UploadError as e:
                return jsonify({"success": False, "error": str(e)}), 500

        return jsonify({
            "success":  True,
            "progress": progress,
            "message":  f"Chunk {chunk_index + 1}/{total_chunks} uploaded",
        })
    except Exception as e:
        logger.error(f"Unexpected error in upload_chunks: {e}", exc_info=True)
        return jsonify({"success": False, "error": "Internal server error"}), 500


@app.route("/parse_file", methods=["POST"])
@login_required
@csrf.exempt
def parse_file():
    """
    Parseert EDF-kanalen na assembly.
    UITGEBREID: genereert UUID job_id en slaat filepath op in Redis
    zodat /channel-select/<job_id> en /analyze dit kunnen ophalen.
    """
    try:
        file_id = request.form.get("file_id")
        if not file_id:
            return jsonify({"success": False, "error": "Missing file_id"}), 400

        if not _FILE_ID_RE.match(file_id):
            return jsonify({"success": False, "error": "Invalid file_id"}), 400
        # Alleen de eigen upload: de sleutel draagt de gebruiker.
        filepath_bytes = redis_conn.get(upload_key(current_user.id, file_id, "filepath"))
        if not filepath_bytes:
            return jsonify({"success": False, "error": "File not found. Please upload again."}), 400
        _orig = redis_conn.get(upload_key(current_user.id, file_id, "origname"))
        original_name = _orig.decode("utf-8") if _orig else ""

        filepath = filepath_bytes.decode("utf-8")
        if not os.path.exists(filepath):
            return jsonify({"success": False, "error": "File no longer exists on server"}), 400

        try:
            processor = EDFProcessor(app.config["MPLCONFIGDIR"])
            channels  = processor.parse_channels(filepath)

            # ── NIEUW: UUID job_id voor uitgebreide analyse ──
            job_id = str(uuid.uuid4())
            redis_conn.set(f"{job_id}_filepath", filepath, ex=7200)       # 2 uur
            redis_conn.set(f"{job_id}_orig_file_id", file_id, ex=7200)
            # Job-registry: hier al vastleggen, niet pas bij /analyze.
            # /channel-select/<job_id> komt hiertussen en heeft de rij nodig.
            _register_job(job_id, current_user,
                          filename=original_name or os.path.basename(filepath),
                          status="parsed")
            logger.info("job_id %s gekoppeld aan %s", job_id, os.path.basename(filepath))

            return jsonify({
                "success":  True,
                "job_id":   job_id,          # ← nieuw: frontend stuurt hiermee naar /channel-select/
                "eeg":      channels["eeg"],
                "eog":      channels["eog"],
                "emg":      channels["emg"],
                "ecg":      channels.get("ecg", []),
                "others":   channels["others"],
                "all":      channels["all"],
                "message":  "File parsed successfully.",
            })
        except EDFProcessingError as e:
            logger.error(f"EDF processing error: {e}")
            return jsonify({"success": False, "error": f"Failed to parse EDF file: {str(e)}"}), 400
        except Exception as e:
            logger.error(f"Unexpected error parsing EDF: {e}", exc_info=True)
            return jsonify({"success": False, "error": "Failed to parse EDF file"}), 500

    except Exception as e:
        logger.error(f"Unexpected error in parse_file: {e}", exc_info=True)
        return jsonify({"success": False, "error": "Internal server error"}), 500


# De oude enkelvoudige pipeline (/process_file, /processing, process_file_with_channels) en de
# voortgangsroutes van de upload zijn in 0.40.6 geschrapt: de interface gebruikte ze niet meer,
# /process_file nam een vrij serverpad aan en /download/<pad> serveerde elk bestand uit de
# processed-map aan elke ingelogde gebruiker.


def _sas_type(ahi, central_ahi):
    """Classificeer een studie als OSAS of CSAS voor de geschiedenis-lijst.

    CSAS (centraal-predominant) volgens de AASM-conventie zodra de centrale
    events ≥ 50% van de totale AHI uitmaken; anders OSAS. Onder AHI 5 is er
    geen klinisch relevant slaapapneusyndroom → None (geen type-badge).
    Dit is een lijst-heuristiek; het rapport geeft de volledige verdeling.
    """
    try:
        ahi = float(ahi)
    except (TypeError, ValueError):
        return None
    if ahi < 5:
        return None
    try:
        cai = float(central_ahi)
    except (TypeError, ValueError):
        cai = 0.0
    return "CSAS" if ahi > 0 and (cai / ahi) >= 0.5 else "OSAS"


def _fmt1(value):
    """Eén decimaal, of '—' als het getal er niet is."""
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return "—"


@app.route("/results")
@login_required
def results():
    """Geschiedenis — samengevoegd met het overzicht (v0.18.3).

    Er waren twee views op dezelfde studies, met net andere kolommen: de
    geschiedenis had OAHI, centrale index en het OSAS/CSAS-onderscheid, het
    overzicht had grade, ODI, PLMi, signaalkwaliteit, archief en het
    site-filter. Wie een getal zocht moest weten in welke van de twee het
    stond. Beide kolomsets staan nu in één chronologische lijst.

    Deze route blijft bestaan als doorverwijzing: er staan bladwijzers naar
    /results en de sneltoets `g h` gaat hierheen.
    """
    return redirect(url_for("dashboard"))


def _resolved_study_set(user):
    """De studieprofiel-set van de site van deze gebruiker, gevalideerd.

    Retourneert ``{}`` wanneer er niets is geconfigureerd of de configuratie
    niet valideert. Een ongeldige set stil laten doorgaan zou een vergelijking
    opleveren die iets anders draait dan de studie denkt; die fout hoort bij
    het instellen thuis (`admin_set_study_profile_set` weigert hem daar al) en
    niet 46 minuten later in een worker.
    """
    try:
        from profile_matrix import validate_study_set
        site = getattr(user, "site", None)
        raw = getattr(site, "study_profile_set", None) if site else None
        if not raw:
            return {}
        resolved, errors = validate_study_set(json.loads(raw))
        if errors:
            logger.warning("[study] set van site %s ongeldig, geen "
                           "vergelijking: %s", getattr(site, "id", "?"), errors)
            return {}
        return resolved
    except Exception as e:  # noqa: BLE001
        logger.warning("[study] set niet leesbaar: %s", e)
        return {}


@app.route("/uploads/logos/<path:filename>")
@login_required
def serve_logo(filename):
    """Serveer het logo van een studie voor de rapport-preview, achter de poort van die studie."""
    job_id = job_id_of_logo(filename)
    if job_id is None:
        abort(404)
    _require_job_access(job_id)
    pad = find_report_logo(filename, upload_folder=app.config["UPLOAD_FOLDER"])
    if pad is None:
        abort(404)
    return send_from_directory(os.path.dirname(pad), os.path.basename(pad))


# ═══════════════════════════════════════════════════════════════
# NIEUW: KANAALKEUZE UI
# ═══════════════════════════════════════════════════════════════

@app.route("/channel-select/<job_id>")
@login_required
@job_access_required
def channel_select(job_id):
    """
    Kanaalkeuze-pagina na EDF-upload.
    Toont zowel EEG/EOG/EMG-selectie als respiratoire kanaalkeuze
    en een formulier voor patiëntgegevens.
    """
    # v0.9.0: laad alle historische profielen voor de dropdown.
    # v0.9.5: annoteer profielen met LightGBM-classifier via een
    # "🤖 ML" suffix zodat de gebruiker direct ziet welke profielen
    # de v0.6.0 candidate-level re-classifier toepassen (default
    # alleen mesa_shhs).
    #
    # v0.22.0: de FAMILIE gaat mee naar de template. Tot nu toe bouwde deze
    # lijst zich uit `PROFILES` zonder familiefilter en groepeerde de template
    # alleen op de `aasm_version`-string. Daardoor stond elk exploratory profiel
    # tussen de klinische, visueel niet te onderscheiden — en zodra psgscoring
    # er een bijkrijgt, verschijnt dat automatisch in de klinische lijst zonder
    # dat iemand dat besluit. Dat is precies wat er bij psgscoring 0.19.0
    # gebeurde: vier enveloppe-armen, waarvan er één op twee cohorten is
    # AFGEWEZEN, zouden naast `aasm_v3_rec` in dezelfde optgroep zijn geland.
    #
    # `family` komt uit psgscoring zelf en is daar door een test vastgepind, dus
    # dit is geen tweede lijst die uit de pas kan lopen.
    try:
        from psgscoring.profiles import PROFILES as _PSG_PROFILES
        available_profiles = []
        for name, p in _PSG_PROFILES.items():
            label = p.display_name
            if getattr(p.post_processing, "ml_classifier_path", None):
                label = f"{label} 🤖 ML"
            available_profiles.append((name, label, p.aasm_version, p.family))
    except Exception:
        # Terugval zonder psgscoring: alleen de aanbevolen standaard. Een
        # hardgecodeerde familie hier zou de bron kunnen tegenspreken, dus houd
        # de lijst zo kort dat dat niet kan.
        available_profiles = [
            ("aasm_v3_rec", "AASM v3 — Recommended", "v3", "clinical"),
        ]

    filepath_bytes = redis_conn.get(f"{job_id}_filepath")
    if not filepath_bytes:
        flash(get_translation("session_expired", session.get("lang","en")), "danger")
        return redirect(url_for("upload_file"))

    filepath = filepath_bytes.decode("utf-8")
    if not os.path.exists(filepath):
        flash(get_translation("file_not_available", session.get("lang","en")), "danger")
        return redirect(url_for("upload_file"))

    try:
        raw          = read_raw_signal(filepath, preload=False, verbose=False)
        channels     = raw.ch_names
        sfreq        = raw.info["sfreq"]
        duration_min = round(raw.times[-1] / 60, 1)
        _rij_naam    = _get_job(job_id)
        filename     = (_rij_naam.filename if _rij_naam is not None and _rij_naam.filename
                        else os.path.basename(filepath))

        recording_start = None
        try:
            meas_date = raw.info.get("meas_date")
            if meas_date:
                recording_start = meas_date.strftime("%Y-%m-%dT%H:%M")
        except Exception:
            pass

        # EEG/EOG/EMG auto-classificatie (originele EDFProcessor)
        processor = EDFProcessor()
        parsed    = processor.parse_channels(filepath)

        # Respiratoire kanaaldetectie (nieuw v7.1)
        pneumo_auto = pneumo_detect_channels(channels)

        # v0.8.11: Intelligente EEG-kanaalkeuze — YASA presteert best op C3/C4
        # Prioriteit: C4-M1 > C3-M2 > C4 > C3 > F4 > F3 > Cz > any EEG > first
        EEG_PRIORITY = [
            # Exacte referentieel (AASM standaard)
            "C4-M1", "C3-M2", "C4-A1", "C3-A2",
            # Met streepje-varianten
            "EEG C4-M1", "EEG C3-M2", "EEG C4-A1", "EEG C3-A2",
            # Monopolair centraal
            "C4", "C3", "EEG C4", "EEG C3",
            # Frontaal (goed voor slow waves)
            "F4-M1", "F3-M2", "F4", "F3", "EEG F4", "EEG F3",
            # Centraal z-lijn
            "Cz", "EEG Cz", "CZ", "EEG CZ",
            # Pariëtaal
            "P4", "P3", "EEG P4", "EEG P3",
            # Occipitaal (alpha-detectie)
            "O2", "O1", "EEG O2", "EEG O1",
        ]
        best_eeg = None
        ch_upper_map = {ch.upper().strip(): ch for ch in channels}
        for candidate in EEG_PRIORITY:
            if candidate.upper() in ch_upper_map:
                best_eeg = ch_upper_map[candidate.upper()]
                break
        # Fallback: eerste kanaal uit parsed EEG-lijst
        if not best_eeg and parsed.get("eeg"):
            best_eeg = parsed["eeg"][0]
        # GEEN blinde terugval meer op het eerste kanaal.
        #
        # Hier stond `best_eeg = channels[0]`. Op een polygrafie is dat
        # `Pressure Flow`, en dat kanaal stond dus voorgeselecteerd als EEG.
        # De gebruiker hoefde alleen op "start" te drukken: YASA stageerde op
        # de neusdruk, de artefactdetector keurde alle 1078 epochs af, en het
        # rapport meldde REI 81000,0/u — Ernstig SAS — therapie CPAP.
        #
        # De patroonherkenning in psgscoring weigert dit al (_ROLE_MAY_NOT_TAKE
        # verbiedt de eeg-rol elk flowkanaal); deze regel omzeilde die weigering
        # door willekeurig het eerste kanaal te nemen. Geen EEG in de montage
        # betekent geen EEG-keuze — niet "dan maar iets".
        if not best_eeg:
            logger.info("Geen EEG-kanaal herkend in %d kanalen — geen "
                        "voorselectie (was: het eerste kanaal)", len(channels))
        else:
            logger.info("Beste EEG-kanaal: %s (uit %d kanalen)",
                        best_eeg, len(channels))

        # Patiëntgegevens uit EDF-header (v0.8.22: eigen parser i.p.v. MNE)
        # MNE's subject_info is onbetrouwbaar: his_id bevat vaak patient_code
        # i.p.v. naam. Onze parser leest de raw 80-byte velden correct.
        from psgscoring.pipeline import _parse_edf_patient_info
        edf_pat = _parse_edf_patient_info(raw)

        edf_lastname = ""
        edf_firstname = ""
        # Vrije recordertekst is geen naam: op 80722e9c prefillde dit veld
        # "20260629 Anonymous01 Height 169 cm. We" als achternaam+voornaam.
        # Zelfde regel als _edf_naam_bruikbaar in generate_pdf_report.py:
        # geen cijfers, hooguit vier woorden — anders leeg laten.
        _naam_ok = False
        if edf_pat.get("name"):
            _tk = edf_pat["name"].split()
            _naam_ok = (0 < len(_tk) <= 4 and
                        not any(any(c.isdigit() for c in w) for w in _tk))
        if _naam_ok:
            parts = edf_pat["name"].split()
            if len(parts) >= 2:
                # v0.8.37: Handle Belgian/Dutch compound surnames
                # (Van, De, Van de, Van den, Van der, etc.)
                _PREFIXES = {
                    "van", "de", "den", "der", "het", "ten", "ter",
                    "le", "la", "du", "des", "von", "zu",
                }
                _COMPOUND = {
                    ("van", "de"), ("van", "den"), ("van", "der"),
                    ("van", "het"), ("de", "la"), ("von", "der"),
                }
                prefix_len = 0
                lp = [p.lower() for p in parts]
                # Check two-word prefix first (Van de, Van den, etc.)
                if len(lp) >= 3 and (lp[0], lp[1]) in _COMPOUND:
                    prefix_len = 2
                # Then single-word prefix (Van, De, etc.)
                elif len(lp) >= 3 and lp[0] in _PREFIXES:
                    prefix_len = 1

                if prefix_len > 0 and len(parts) > prefix_len + 1:
                    # Surname = prefix + next word(s) until we hit a clear firstname
                    # Heuristic: prefix + 1 word = surname, rest = firstname
                    edf_lastname = " ".join(parts[:prefix_len + 1])
                    edf_firstname = " ".join(parts[prefix_len + 1:])
                else:
                    edf_lastname = parts[0]
                    edf_firstname = " ".join(parts[1:])
            else:
                edf_lastname = edf_pat["name"]

        sex_str = {"M": "M", "F": "V"}.get(edf_pat.get("sex", ""), "")

        dob_str = ""
        if edf_pat.get("birthdate"):
            dob_str = edf_pat["birthdate"][:10]  # ISO date
        elif edf_pat.get("birthday_str"):
            dob_str = edf_pat["birthday_str"]

        patient_prefill = {
            "patient_id":        edf_pat.get("patient_code") or "",
            "patient_name":      edf_lastname,
            "patient_firstname": edf_firstname,
            "dob":               dob_str,
            "sex":               sex_str,
            "equipment":         edf_pat.get("equipment") or "",
            "technician":        edf_pat.get("technician") or "",
            "recording_date":    edf_pat.get("recording_date") or "",
        }

    except Exception as e:
        logger.error(f"Fout bij laden EDF voor kanaalkeuze: {e}", exc_info=True)
        flash(get_translation("edf_read_error", session.get("lang","en")) + f": {e}", "danger")
        return redirect(url_for("upload_file"))

    return render_template(
        "channel_select.html",
        job_id           = job_id,
        channels         = channels,
        parsed           = parsed,
        pneumo_auto      = pneumo_auto,      # auto-gedetecteerde pneumo-kanalen
        best_eeg         = best_eeg,         # v0.8.11: optimaal EEG-kanaal
        sfreq            = sfreq,
        duration_min     = duration_min,
        filename         = filename,
        recording_start  = recording_start,
        patient_prefill  = patient_prefill,  # EDF-header patiëntdata
        available_profiles = available_profiles,  # v0.9.0: 8 historische profielen
        header_ids       = _header_identifiers(filepath),  # v0.18.3: anonimisatie
        # v0.26.0: het vinkje voor de profielvergelijking verschijnt alleen
        # wanneer de site een studieprofiel-set heeft. Zonder set is er niets
        # te vergelijken en zou een uitgegrijsd vinkje alleen vragen oproepen.
        study_set        = _resolved_study_set(current_user),
    )


# ═══════════════════════════════════════════════════════════════
# EDF-ANONIMISATIE — tweede route: na het opladen, hier ter plekke
# ═══════════════════════════════════════════════════════════════
# De eerste route zit in de browser (upload.html + static/edf_anonymize.js):
# daar verlaat de identificeerbare header deze computer nooit. Wie dat niet
# gekozen heeft, kan het hier alsnog doen — met de velden erbij, zodat hij ziet
# wat hij weggooit. Beide routes volgen dezelfde regels uit edf_anonymize.py.

def _header_identifiers(filepath: str):
    """Wat er nu in de EDF-header staat, of None als het niet te lezen is."""
    try:
        from edf_anonymize import read_identifiers
        return read_identifiers(filepath)
    except Exception as e:  # noqa: BLE001 — de pagina mag hier niet op vallen
        logger.warning("EDF-header niet te lezen voor anonimisatie: %s", e)
        return None


def _analysis_window_s(van, tot):
    """Handmatig analysevenster voor een polygrafie (minuten na opnamestart) -> seconden of None."""
    from polygraphy_window import analysis_window_s
    return analysis_window_s(van, tot)


def _split_breakpoint_s(waarde):
    """Minuten na opnamestart -> seconden, of None bij onbruikbare invoer.

    Liever geen breekpunt dan een verkeerd breekpunt: een typefout mag niet
    stilzwijgend de halve nacht als 'therapie' bestempelen.
    """
    try:
        m = float(str(waarde).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    return m * 60.0 if m > 0 else None


@app.route("/anonymize/<job_id>", methods=["POST"])
@login_required
@job_access_required
def anonymize_job_edf(job_id):
    """Herschrijf de EDF-header van een reeds geüploade opname.

    Schrijft 256 bytes op offset 0 en raakt de signaaldata niet aan. Er wordt
    bewust geen kopie gemaakt: een half geslaagde kopieeractie op een bestand
    van enkele GB is een groter risico dan deze ene write, en het origineel
    hoort hier juist NIET te blijven staan.
    """
    filepath_bytes = redis_conn.get(f"{job_id}_filepath")
    if not filepath_bytes:
        flash(get_translation("session_expired", session.get("lang", "en")), "danger")
        return redirect(url_for("upload_file"))

    filepath = filepath_bytes.decode("utf-8")
    study_code = request.form.get("study_code", "")
    try:
        from edf_anonymize import anonymize_file_in_place
        after = anonymize_file_in_place(filepath, study_code=study_code)
        # Nooit de oude waarden loggen — dat is precies de PHI die weg moet.
        logger.info("EDF-header geanonimiseerd voor job %s (code=%s)",
                    job_id, after.patient.split(" ")[0] if after.patient else "?")
        flash(get_translation("anon_done", session.get("lang", "en")), "success")
    except Exception as e:  # noqa: BLE001
        logger.warning("Anonimisatie mislukt voor job %s: %s", job_id, e)
        flash(get_translation("anon_failed", session.get("lang", "en")), "danger")

    return redirect(url_for("channel_select", job_id=job_id))


# ═══════════════════════════════════════════════════════════════
# NIEUW: UITGEBREIDE ANALYSE STARTEN
# ═══════════════════════════════════════════════════════════════

_RQ_BEZIG = ("queued", "started", "deferred", "scheduled")


def _rq_status(rq_id: str) -> str:
    return RQJob.fetch(rq_id, connection=redis_conn).get_status()


def _analysis_running(job_id: str) -> bool:
    """True als er voor deze studie een analyse in de wachtrij staat of loopt."""
    try:
        rq_id = redis_conn.get(f"{job_id}_rq_id")
        if not rq_id:
            return False
        rq_id = rq_id.decode("utf-8") if isinstance(rq_id, bytes) else rq_id
        return _rq_status(rq_id) in _RQ_BEZIG
    except Exception:  # noqa: BLE001 — een verlopen of onbekende RQ-job loopt niet
        return False


def _job_busy(job_id: str) -> bool:
    """True als er een analyse of een herberekening na hypnogramcorrectie loopt."""
    if _analysis_running(job_id):
        return True
    try:
        rq_id = redis_conn.get(f"{job_id}_regen_rq")
        if not rq_id:
            return False
        rq_id = rq_id.decode("utf-8") if isinstance(rq_id, bytes) else rq_id
        return _rq_status(rq_id) in _RQ_BEZIG
    except Exception:  # noqa: BLE001
        return False


def _busy_response():
    """409 voor een wijziging terwijl de worker rekent.

    De worker schrijft aan het einde het hele resultaatbestand. Wat intussen wordt opgeslagen
    (event, besluit, verslaggegevens) zou daarna stil verdwijnen; de editor wacht alleen in de
    browser, dus de server moet het zelf weigeren.
    """
    return jsonify({
        "status": "error", "success": False, "busy": True,
        "error": get_translation("analysis_already_running", session.get("lang", "en")),
    }), 409


@app.route("/analyze", methods=["POST"])
@login_required
def start_analysis():
    """
    Ontvangt volledige kanaalkeuze (EEG + pneumo) en patiëntgegevens,
    slaat config op en start de uitgebreide RQ-job:
    staging + spindles + SW + REM + bandpower + cycli + artefacten
    + pneumo (AHI, SpO2, positie, PLM, snurk) + PDF + Excel + PSG-rapport.
    """
    job_id    = request.form.get("job_id")
    # Deze route draagt geen <job_id> in de URL en viel daardoor tot 0.40.5 buiten
    # @job_access_required: wie een job-id kende, kon er een analyse op starten en werd
    # eigenaar. Daarom hier dezelfde poort, plus de vorm van het id: een id van één teken
    # werd na de analyse een wisopdracht voor alles dat met dat teken begint.
    if not _JOB_ID_RE.fullmatch(job_id or ""):
        abort(400, description="Ongeldig job-id.")
    _require_job_access(job_id)
    eeg_ch    = request.form.get("eeg_ch")
    eog_ch    = request.form.get("eog_ch") or None
    emg_ch    = request.form.get("emg_ch") or None
    extra_eeg = request.form.getlist("extra_eeg_ch")
    rec_start = request.form.get("recording_start") or None

    # Bij polygrafie bestaat er geen EEG, dus wordt er hier geen aangenomen —
    # wat het formulier ook meestuurt. Het uitschakelen van de keuzelijsten in
    # de browser is comfort; dit is de garantie. Een meegestuurd kanaal zou
    # anders alsnog de staging voeden, en dat is precies de keten die
    # "REI 81000,0/u — Ernstig SAS" opleverde.
    from study_type import is_polygraphy
    if is_polygraphy(request.form.get("study_type", "")):
        if eeg_ch or eog_ch or emg_ch or extra_eeg:
            logger.info("[analyze] Polygrafie: meegestuurde staging-kanalen "
                        "genegeerd (eeg=%r eog=%r emg=%r extra=%d)",
                        eeg_ch, eog_ch, emg_ch, len(extra_eeg))
        eeg_ch, eog_ch, emg_ch, extra_eeg = None, None, None, []

    # ── Pneumo-kanalen (v7.1) ──
    # flow_thermistor + flow_pressure zijn de twee AASM-sensoren (apneu resp.
    # hypopneu). Ze stonden niet in deze lijst, dus ze kwamen uitsluitend uit
    # auto-detectie en waren voor de gebruiker onbereikbaar.
    pneumo_channels = {}
    for ch_type in ["flow", "flow_pressure", "flow_thermistor",
                    "thorax", "abdomen", "spo2", "pulse",
                    "ecg", "position", "snore", "leg_l", "leg_r",
                    # Eén ongezijderd beenkanaal. psgscoring gebruikt deze rol
                    # alleen als leg_l en leg_r ontbreken.
                    "leg"]:
        val = request.form.get(f"pneumo_{ch_type}") or None
        if val:
            pneumo_channels[ch_type] = val

    # ── Patiëntgegevens (v8.0) ──
    patient_info = {
        "patient_name":      request.form.get("patient_name", "").strip(),
        "patient_firstname": request.form.get("patient_firstname", "").strip(),
        "patient_id":        request.form.get("patient_id",   "").strip(),
        "dob":               request.form.get("dob",          "").strip(),
        "sex":               request.form.get("sex",          "").strip(),
        "address":           request.form.get("address",      "").strip(),
        "bmi":               request.form.get("bmi",          "").strip(),
        "weight_kg":         request.form.get("weight_kg",    "").strip(),
        "height_cm":         request.form.get("height_cm",    "").strip(),
        "diagnosis":         request.form.get("diagnosis",    "").strip(),
        "comments":          request.form.get("comments",     "").strip(),
        "scorer":            request.form.get("scorer", "").strip() or current_user.username,
        "institution":       request.form.get("institution",  "").strip(),
        # v0.8.37: klinische velden (Medatec-pariteit)
        "ess":               request.form.get("ess",          "").strip() or None,
        "indication":        request.form.get("indication",   "").strip(),
        "referring_physician": request.form.get("referring_physician", "").strip(),
    }

    # Een polygrafie heeft per definitie geen EEG. Zolang dit veld verplicht
    # was, vulde de gebruiker er iets anders in om verder te kunnen — op een
    # echte opname werd dat de neusdruk. YASA stageerde vervolgens op een
    # flowsignaal, de artefactdetector keurde daarop ALLE 1078 epochs af, en
    # daarmee viel de noemer van elke index weg: 81 hypopnees werden
    # "REI 81000,0/u - Ernstig SAS - therapie CPAP".
    #
    # Bij polygrafie hoort er geen staging te draaien, dus hoort dit veld ook
    # niet gevraagd te worden. De indices gaan dan over registratietijd (REI),
    # precies zoals het rapport altijd al beweerde te doen.
    from study_type import requires_eeg_channel
    if not job_id or (not eeg_ch and requires_eeg_channel(
            request.form.get("study_type", ""))):
        flash(get_translation("job_eeg_required", session.get("lang","en")), "danger")
        return redirect(url_for("upload_file"))

    filepath_bytes = redis_conn.get(f"{job_id}_filepath")
    if not filepath_bytes:
        flash(get_translation("session_expired", session.get("lang","en")), "danger")
        return redirect(url_for("upload_file"))
    filepath = filepath_bytes.decode("utf-8")

    if not os.path.exists(filepath):
        flash(get_translation("file_not_available", session.get("lang","en")), "danger")
        return redirect(url_for("upload_file"))

    # Een tweede indiening terwijl de eerste nog loopt zou twee workers op hetzelfde
    # resultaatbestand laten schrijven.
    if _job_busy(job_id):
        flash(get_translation("analysis_already_running", session.get("lang", "en")), "warning")
        return redirect(url_for("job_status", job_id=job_id))

    # Eigenaar en site van een bestaande studie blijven wat ze waren: een collega die
    # heranalyseert wordt geen eigenaar (en krijgt dus geen wisrecht).
    _rij = _get_job(job_id)
    if _rij is not None and (_rij.owner_id is not None or _rij.owner_username):
        _eigenaar, _site = _rij.owner_username, _rij.site_id
        _eigenaar_user = None
    else:
        # Een studie van vóór de Job-tabel heeft haar eigenaar alleen in de JSON-bestanden.
        _eigenaar, _site = _job_owner_from_disk(job_id)
        if _eigenaar:
            _eigenaar_user = User.query.filter_by(username=_eigenaar).first()
        else:
            _eigenaar, _site = current_user.username, current_user.site_id
            _eigenaar_user = current_user

    # Config opslaan voor de worker
    cfg = {
        "job_id":           job_id,
        "edf_path":         filepath,
        "eeg_ch":           eeg_ch,
        "eog_ch":           eog_ch,
        "emg_ch":           emg_ch,
        "extra_eeg_ch":     extra_eeg if extra_eeg else [eeg_ch],
        "recording_start":  rec_start,
        "pneumo_channels":  pneumo_channels,   # nieuw v7.1
        "patient_info":     patient_info,       # nieuw v7.1
        # v0.8.11: multi-site toegangscontrole
        "site_id":          _site,
        "owner_username":   _eigenaar,
        "language":         session.get("lang", "en"),
        # v0.8.22: scoring profiel
        "scoring_profile":  request.form.get("scoring_profile") or app.config.get("DEFAULT_SCORING_PROFILE", "aasm_v3_rec"),
        # Split-night: "off" (default), "auto" of "manual". Bij "manual" geeft
        # de gebruiker het tijdstip van CPAP-start in minuten na opnamestart;
        # dat wint altijd van de detector, want wie erbij was weet het beter.
        "split_night": request.form.get("split_night", "off"),
        "split_night_breakpoint_s": _split_breakpoint_s(
            request.form.get("split_night_minutes")),
        # v0.39.0: handmatig analysevenster voor een polygrafie (lights off/on in minuten na
        # opnamestart). Leeg = het automatische venster op signaalgeldigheid (psgscoring 0.37.0).
        "analysis_window_s": _analysis_window_s(
            request.form.get("analysis_from_minutes"),
            request.form.get("analysis_to_minutes")),
        # v0.26.0: de studieprofiel-set wordt HIER opgelost, niet in de worker.
        # De weblaag heeft de database; een RQ-worker leest alleen zijn config.
        # Dat houdt `validate_study_set` op één plek in plaats van twee, en het
        # betekent dat een site zonder studieconfiguratie geen vergelijking
        # inschakelt — de optie bestaat dan simpelweg niet.
        # Alleen wanneer de gebruiker het bij DEZE opname heeft aangevinkt.
        # Aan-voor-de-hele-site zou betekenen dat twintig opnames per nacht
        # vijftien uur rekenwerk in de wachtrij zetten voor rapporten die
        # misschien niemand opent; de vergelijking kan ook achteraf worden
        # aangevraagd op de resultatenpagina.
        "study_profile_set": (_resolved_study_set(current_user)
                              if request.form.get("study_comparison") else {}),
        "study_type":       request.form.get("study_type", "diagnostic_psg"),
        # v0.9.8: optional ML arousal re-classifier (preview).
        # Checkbox value is "on" if checked, absent otherwise.
        "arousal_lgbm":     bool(request.form.get("arousal_lgbm")),
    }
    cfg_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_config.json")
    write_json_atomic(cfg_path, cfg)

    # Job-registry bijwerken: dezelfde eigenaar/site als in de config-JSON. De bestandsnaam
    # blijft de oorspronkelijke naam uit /parse_file; de naam op schijf is willekeurig.
    _register_job(job_id, _eigenaar_user,
                  filename=(_rij.filename if _rij is not None and _rij.filename
                            else os.path.basename(filepath)),
                  status="submitted", site_id=_site)

    # RQ-job starten
    try:
        rq_job = queue.enqueue(
            "tasks.run_analysis_job",
            args=(job_id,),
            job_timeout=int(_cfg("JOB_TIMEOUT_SECONDS", 900)),
            result_ttl=86400,
        )
        # Koppel app job_id aan RQ job_id zodat de status-API het kan vinden
        redis_conn.set(f"{job_id}_rq_id", rq_job.id, ex=86400)
        logger.info(f"Analyse gestart: job_id={job_id}, rq={rq_job.id}")
    except Exception as e:
        logger.error(f"Fout bij starten analyse-job: {e}", exc_info=True)
        flash(get_translation("worker_unavailable", session.get("lang","en")), "danger")
        return redirect(url_for("channel_select", job_id=job_id))

    return redirect(url_for("job_status", job_id=job_id))


# ═══════════════════════════════════════════════════════════════
# NIEUW: JOB STATUS (HTML + AJAX)
# ═══════════════════════════════════════════════════════════════

@app.route("/status/<job_id>")
@login_required
@job_access_required
def job_status(job_id):
    """Polling-pagina voor lopende uitgebreide analyses."""
    return render_template("job_status.html", job_id=job_id)


@app.route("/api/status/<job_id>")
@login_required
@job_access_required
@csrf.exempt
def api_job_status(job_id):
    """AJAX JSON-endpoint voor job-statuspolling."""
    try:
        # Haal echte RQ job_id op (app job_id ≠ RQ job_id)
        rq_id = redis_conn.get(f"{job_id}_rq_id")
        if rq_id:
            rq_id = rq_id.decode("utf-8") if isinstance(rq_id, bytes) else rq_id
            job    = RQJob.fetch(rq_id, connection=redis_conn)
        else:
            job    = RQJob.fetch(job_id, connection=redis_conn)  # fallback
        status = job.get_status()

        # Lees echte voortgang uit Redis (geschreven door worker)
        progress = {}
        try:
            raw = redis_conn.hgetall(f"job:{job_id}:progress")
            if raw:
                progress = {
                    k.decode("utf-8") if isinstance(k, bytes) else k:
                    v.decode("utf-8") if isinstance(v, bytes) else v
                    for k, v in raw.items()
                }
        except Exception:
            pass

        response = {
            "status":   str(status),
            "done":     status == "finished",
            "failed":   status == "failed",
            "progress": progress,
        }
        if status == "failed":
            response["error"] = str(job.exc_info) if job.exc_info else "Onbekende fout"
        if status == "finished":
            upload_folder = app.config["UPLOAD_FOLDER"]
            response["has_pdf"]   = os.path.exists(
                os.path.join(upload_folder, f"{job_id}_rapport.pdf"))
            response["has_excel"] = os.path.exists(
                os.path.join(upload_folder, f"{job_id}_rapport.xlsx"))
            response["has_psg"]   = os.path.exists(
                os.path.join(upload_folder, f"{job_id}_rapport.pdf"))
            response["has_edfplus"] = os.path.exists(
                os.path.join(upload_folder, f"{job_id}_scored.edf"))
        return jsonify(response)

    except NoSuchJobError:
        result_file = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_results.json")
        if os.path.exists(result_file):
            upload_folder = app.config["UPLOAD_FOLDER"]
            return jsonify({
                "status":    "finished",
                "done":      True,
                "failed":    False,
                "has_pdf":   os.path.exists(os.path.join(upload_folder, f"{job_id}_rapport.pdf")),
                "has_excel": os.path.exists(os.path.join(upload_folder, f"{job_id}_rapport.xlsx")),
                "has_psg":   os.path.exists(os.path.join(upload_folder, f"{job_id}_rapport.pdf")),
                "has_edfplus": os.path.exists(os.path.join(upload_folder, f"{job_id}_scored.edf")),
            })
        return jsonify({"status": "not_found", "done": False, "failed": False}), 404

    except Exception as e:
        logger.error(f"Fout bij ophalen job-status {job_id}: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════
# NIEUW: UITGEBREIDE RESULTATEN (HTML tabs + PDF + Excel)
# ═══════════════════════════════════════════════════════════════

@app.route("/results/<job_id>")
@login_required
@job_access_required
def show_results(job_id):
    """Uitgebreide resultatenpagina: YASA-tabs + pneumo-sectie."""
    _require_job_access(job_id)
    # Een polygrafie (en elk ouder resultaat) mist blokken waar het sjabloon op rekent.
    data   = normalize_results(_load_results(job_id))
    _ss = data.get("sleep_statistics")
    if isinstance(_ss, dict) and isinstance(_ss.get("stats"), dict):
        # Naast YASA's Lat_REM (vanaf begin opname) de REM-latentie vanaf het inslapen (AASM).
        _ss["stats"] = with_rem_latency(_ss["stats"])
    pneumo = data.get("pneumo", {})
    # v0.26.0: het profielrapport is een apart onderzoeksdocument. De pagina
    # toont de link alleen als het bestand er is, en de aanvraagknop alleen als
    # de site een studieprofiel-set heeft -- anders is er niets te vergelijken.
    _study_set = _resolved_study_set(current_user)
    _profile_pdf = os.path.join(app.config["UPLOAD_FOLDER"],
                                f"{job_id}_profielrapport.pdf")
    return render_template(
        "results_extended.html",
        data=data, job_id=job_id, pneumo=pneumo,
        rv=respiratory_view(data),
        study_set=_study_set,
        has_profile_report=os.path.exists(_profile_pdf),
    )


@app.route("/review/<job_id>")
@login_required
@job_access_required
@requires_role("admin")
def event_review(job_id):
    """Visuele controle van de gescoorde respiratoire events.

    Alleen voor beheerders: dit toont ruwe signalen en is bedoeld om de
    scoring te BEOORDELEN, niet om een uitslag te lezen.

    Beide poorten staan er bewust, en de VOLGORDE is bewust:
    `job_access_required` eerst, `requires_role` daarna. Wie geen recht heeft
    op de job krijgt dan dezelfde weigering als op elke andere job-route
    (terug naar het dashboard) in plaats van de rol-weigering, en de
    gedeelde toets in test_job_access.py blijft één regel bewaken voor alle
    routes. De rolpoort bijt daarna nog voor wie de job wél mag zien maar
    geen beheerder is.

    Het verzoek duurt seconden en dat is inherent — de EDF-lezing is de
    kostenpost (zie `event_review.load_panel_raw`), niet het tekenen.
    """
    from event_review import (
        DEFAULT_PANELS,
        MAX_PANELS,
        attach_verdicts,
        build_review_panels,
        channel_map_for,
        load_verdicts,
        resolve_edf_path,
        select_review_events,
    )

    _require_job_access(job_id)
    data   = _load_results(job_id)
    pneumo = data.get("pneumo", {}) or {}

    try:
        n = int(request.args.get("n", DEFAULT_PANELS))
    except (TypeError, ValueError):
        n = DEFAULT_PANELS
    n = max(1, min(n, MAX_PANELS))

    events   = select_review_events(pneumo, n=n)
    attach_verdicts(events, load_verdicts(job_id, app.config["UPLOAD_FOLDER"]))
    ch_map   = channel_map_for(data)
    edf_path = resolve_edf_path(job_id, app.config["UPLOAD_FOLDER"])

    panels, reden = [], None
    if not events:
        reden = "no_events"
    elif not ch_map:
        reden = "no_channel_map"
    elif not edf_path:
        # De EDF wordt na anonimisering of opruiming verwijderd; de
        # resultaten blijven. Dan is er niets te tekenen en zegt de pagina dat.
        reden = "no_edf"
    else:
        hypno = _review_hypnogram(data)
        panels = build_review_panels(
            edf_path, ch_map, events, hypno=hypno,
            all_events=(pneumo.get("respiratory", {}) or {}).get("events") or [])
        if not panels:
            reden = "render_failed"

    logger.info("eventcontrole %s door %s: %d panelen",
                job_id, current_user.username, len(panels))
    return render_template(
        "event_review.html",
        job_id=job_id, panels=panels, reason=reden, n=n,
        max_panels=MAX_PANELS,
        summary=(pneumo.get("respiratory", {}) or {}).get("summary", {}) or {},
        profile=(pneumo.get("meta", {}) or {}).get("scoring_profile"),
    )


@app.route("/review/<job_id>/verdict", methods=["POST"])
@login_required
@job_access_required
@requires_role("admin")
def event_review_verdict(job_id):
    """Leg het oordeel van de beoordelaar vast over één event.

    **Dit verandert de AHI niet.** Bewust: een klinisch rapport waarvan het
    hoofdgetal verschuift omdat iemand op een knop drukt is niet meer te
    reconstrueren — je kunt dan niet zeggen welke AHI in het dossier stond toen
    de brief werd geschreven. De oordelen leven ernaast, in
    `{job_id}_review.json`, en zijn bedoeld als gelabelde dataset.

    Geen `@csrf.exempt`, anders dan de oudere API-routes hier: dit endpoint
    schrijft en de pagina kan de token even goed in de `X-CSRFToken`-header
    meesturen.
    """
    from event_review import ALG_REJECTED, ALG_SCORED, VERDICTS, save_verdict

    _require_job_access(job_id)
    req = request.get_json(silent=True) or {}
    try:
        onset_s = float(req.get("onset_s"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "error": "onset_s ontbreekt"}), 400
    verdict = req.get("verdict")
    if verdict not in VERDICTS:
        return jsonify({"status": "error", "error": "onbekend oordeel"}), 400
    algorithm = req.get("algorithm")
    if algorithm not in (ALG_SCORED, ALG_REJECTED):
        return jsonify({"status": "error", "error": "onbekende herkomst"}), 400

    data   = _load_results(job_id)
    pneumo = data.get("pneumo", {}) or {}
    record = save_verdict(
        job_id, app.config["UPLOAD_FOLDER"],
        onset_s=onset_s, verdict=verdict, event_type=req.get("type"),
        algorithm=algorithm, user=current_user.username,
        note=req.get("note", ""),
        profile=(pneumo.get("meta", {}) or {}).get("scoring_profile"),
        psgscoring_version=PSGSCORING_VERSION,
    )
    logger.info("eventcontrole %s: %s op t=%.1f door %s",
                job_id, verdict, onset_s, current_user.username)
    return jsonify({"status": "ok", "verdict": record})


def _report_lang(job_id: str, data: dict) -> str:
    """De taal van het oorspronkelijke verslag; de sessietaal alleen als die onbekend is."""
    return report_language(data, app.config["UPLOAD_FOLDER"], job_id,
                           default=session.get("lang", "en"))


def _serve_fresh_report(job_id, path, gen_fn, download_name, mimetype, kind):
    """Serve a derived report artifact, guaranteeing it reflects the current
    results and is never served from a stale browser cache.

    A re-analysis (`run_analysis_job`, same job_id) rewrites `_results.json` and
    regenerates the artifact, but two things previously let a client keep an old
    copy: (1) the download URL is identical across re-analyses, so the browser
    served its cached PDF; (2) the on-the-fly fallback only fired when the file
    was *missing*, not when it was *older than the results*. So a fixed re-score
    (e.g. RDI/RERA restored on a Cheyne-Stokes patient) could still hand back the
    pre-fix report. This regenerates when stale and sends no-cache headers.
    """
    results_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_results.json")
    stale = (not os.path.exists(path)) or (
        os.path.exists(results_path)
        and os.path.getmtime(path) < os.path.getmtime(results_path)
    )
    if stale:
        try:
            gen_fn()
        except Exception as e:
            logger.error("%s genereren mislukt voor %s: %s", kind, job_id, e, exc_info=True)
            # Nooit het oude bestand als het huidige. Tot 0.40.2 gebeurde dat hier wél
            # zodra er nog een oud bestand lag: alleen een ontbrekend bestand gaf een fout.
            abort(500, description=f"{kind} kon niet gegenereerd worden: {e}")
    resp = send_file(path, as_attachment=True, download_name=download_name, mimetype=mimetype)
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/results/<job_id>/pdf")
@login_required
@job_access_required
def download_pdf(job_id):
    """Download PDF-rapport. (Re)genereert wanneer verouderd t.o.v. results."""
    _require_job_access(job_id)
    pdf_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_rapport.pdf")

    def _gen():
        from generate_pdf_report import generate_pdf_report
        _data = _load_results(job_id)
        generate_pdf_report(_data, pdf_path, lang=_report_lang(job_id, _data))

    return _serve_fresh_report(
        job_id, pdf_path, _gen,
        download_name=f"slaaprapport_{job_id[:8]}.pdf",
        mimetype="application/pdf", kind="PDF")


@app.route("/results/<job_id>/profielvergelijking", methods=["POST"])
@login_required
@job_access_required
def request_profile_comparison(job_id):
    """Vraag alsnog een profielvergelijking aan voor een afgeronde analyse.

    De tegenhanger van het vinkje bij het uploaden. Wie vooraf niet wist dat
    de vraag zou opkomen, hoeft de opname niet opnieuw te draaien.

    Het hypnogram komt uit de opgeslagen resultaten en gaat mee, zodat de
    vergelijking exact dezelfde slaapfasen gebruikt als het klinische rapport.
    Opnieuw stagen zou 90 s kosten en kan een ánder hypnogram opleveren --
    dan zou het profielrapport iets vergelijken dat niet in het rapport staat.
    """
    _require_job_access(job_id)
    lang = session.get("lang", "en")

    study = _resolved_study_set(current_user)
    if not study.get("comparison_profiles"):
        flash(get_translation("study_cmp_no_set", lang), "warning")
        return redirect(url_for("show_results", job_id=job_id))

    results = _load_results(job_id)
    edf_path = results.get("edf_path")
    hypno = ((results.get("staging") or {}).get("hypnogram")) or []
    if not edf_path or not os.path.exists(edf_path):
        flash(get_translation("study_cmp_no_edf", lang), "danger")
        return redirect(url_for("show_results", job_id=job_id))
    if not hypno:
        # Zonder hypnogram zou de vergelijking zelf gaan stagen en mogelijk
        # andere slaapfasen krijgen dan het rapport. Weigeren is eerlijker.
        flash(get_translation("study_cmp_no_hypno", lang), "danger")
        return redirect(url_for("show_results", job_id=job_id))

    try:
        from redis import Redis as _Redis
        from rq import Queue as _Queue
        q = _Queue("study", connection=_Redis(
            host=os.environ.get("YASAFLASKIFIED_REDIS_HOST", "redis"),
            port=int(os.environ.get("YASAFLASKIFIED_REDIS_PORT", 6379))))
        q.enqueue("tasks.run_study_comparison",
                  job_id, edf_path, app.config["UPLOAD_FOLDER"],
                  study["comparison_profiles"], study.get("primary_profile"),
                  # De kanalen van de klinische analyse. Met drie keer None draaide de
                  # vergelijking zonder EOG en viel het arousalmodel terug op een ander
                  # model dan het klinische verslag gebruikte.
                  *_analysis_channels(job_id, app.config["UPLOAD_FOLDER"], results),
                  results.get("pneumo_channels") or {}, hypno,
                  job_timeout="6h")
    except Exception as e:  # noqa: BLE001
        logger.error("[study] handmatig inschakelen mislukt voor %s: %s",
                     job_id, e)
        flash(f"{get_translation('study_cmp_failed', lang)} ({e})", "danger")
        return redirect(url_for("show_results", job_id=job_id))

    logger.info("[study] handmatig aangevraagd voor %s door %s (%d profielen)",
                job_id, current_user.username, len(study["comparison_profiles"]))
    flash(get_translation("study_cmp_queued", lang), "info")
    return redirect(url_for("show_results", job_id=job_id))


@app.route("/results/<job_id>/profielrapport")
@login_required
@job_access_required
def download_profile_report(job_id):
    """Het profielrapport — een ONDERZOEKSDOCUMENT, geen klinisch rapport.

    Anders dan de andere afgeleiden wordt dit bestand NIET on-the-fly
    gegenereerd wanneer het ontbreekt. Het vergt een volledige
    profielvergelijking van tientallen minuten; die achter een download-klik
    hangen zou een verzoek zijn dat stilstaat tot een timeout. Bestaat het
    niet, dan is er geen vergelijking gedraaid, en dat is het eerlijke
    antwoord.

    De bestandsnaam draagt het woord "onderzoek", want een PDF wordt
    doorgestuurd op zijn naam.
    """
    _require_job_access(job_id)
    path = os.path.join(app.config["UPLOAD_FOLDER"],
                        f"{job_id}_profielrapport.pdf")
    if not os.path.exists(path):
        flash(get_translation("profile_report_absent", session.get("lang", "en")),
              "info")
        return redirect(url_for("show_results", job_id=job_id))
    resp = send_file(path, as_attachment=True,
                     download_name=f"onderzoek_profielen_{job_id[:8]}.pdf",
                     mimetype="application/pdf")
    resp.headers["Cache-Control"] = "no-store, must-revalidate"
    return resp


@app.route("/results/<job_id>/excel")
@login_required
@job_access_required
def download_excel(job_id):
    """Download Excel-rapport. (Re)genereert wanneer verouderd t.o.v. results."""
    _require_job_access(job_id)
    xlsx_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_rapport.xlsx")

    def _gen():
        from generate_excel_report import generate_excel_report
        generate_excel_report(_load_results(job_id), xlsx_path)

    return _serve_fresh_report(
        job_id, xlsx_path, _gen,
        download_name=f"slaaprapport_{job_id[:8]}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        kind="Excel")


@app.route("/results/<job_id>/psg")
@login_required
@job_access_required
def download_psg(job_id):
    """
    PSG-rapport = zelfde als PDF-rapport (portrait A4, AASM-conform).
    Redirect naar PDF-download.
    """
    _require_job_access(job_id)
    return redirect(url_for("download_pdf", job_id=job_id))


@app.route("/results/<job_id>/delete", methods=["POST"])
@login_required
@job_access_required
def delete_study(job_id):
    """Verwijder een studie en alle bijhorende bestanden.
    Admin: mag alles verwijderen.
    Andere gebruikers: alleen eigen studies.
    """
    _require_job_access(job_id)
    upload_folder = app.config["UPLOAD_FOLDER"]
    lang = session.get("lang", "en")

    # ── Permissiecheck (v0.12.0: gecentraliseerd in _can_modify_job) ──
    if not _JOB_ID_RE.fullmatch(job_id) or not _can_modify_job(job_id):
        logger.warning("Delete geweigerd: %s probeert %s te verwijderen",
                       current_user.username, job_id)
        flash(get_translation("delete_not_allowed", lang), "danger")
        return redirect(request.referrer or url_for("dashboard"))

    # Bestaat de studie nog?
    if not os.path.exists(os.path.join(upload_folder, f"{job_id}_results.json")):
        logger.warning("Delete: geen results gevonden voor %s", job_id)
        flash(get_translation("study_not_found", lang), "warning")
        return redirect(request.referrer or url_for("dashboard"))

    deleted, errors_list = _delete_job_files(job_id)

    logger.info("Studie verwijderd: %s (%d bestanden, %d fouten) door %s",
                job_id, deleted, len(errors_list), current_user.username)

    if errors_list:
        files_word = get_translation("files_word", lang)
        errors_word = get_translation("errors_word", lang)
        flash(f"{get_translation('study_deleted', lang)} ({deleted} {files_word}, {len(errors_list)} {errors_word})", "warning")
    else:
        flash(get_translation("study_deleted", lang), "success")

    return redirect(request.referrer or url_for("dashboard"))


# ═══════════════════════════════════════════════════════════════
# v0.12.0: BULK-ONDERHOUD  (selecteren + archiveren / verwijderen)
# ═══════════════════════════════════════════════════════════════

@app.route("/studies/bulk", methods=["POST"])
@login_required
def studies_bulk():
    """
    Bulk-actie op meerdere studies tegelijk.
    Form-params:
      action   — 'archive' | 'unarchive' | 'delete'
      job_ids  — herhaalde veldnaam met één job_id per waarde
    Toegang: admin + site-manager. Per studie wordt _can_modify_job afgedwongen.
    """
    lang = session.get("lang", "en")

    # Alleen admin + site-manager mogen bulk-onderhoud
    if not current_user.is_site_manager:
        abort(403, description="Geen toegang tot bulk-onderhoud.")

    action  = request.form.get("action", "")
    job_ids = request.form.getlist("job_ids")
    if action not in ("archive", "unarchive", "delete"):
        flash(get_translation("bulk_invalid_action", lang), "danger")
        return redirect(request.referrer or url_for("dashboard"))
    if not job_ids:
        flash(get_translation("bulk_none_selected", lang), "warning")
        return redirect(request.referrer or url_for("dashboard"))

    done, skipped = 0, 0
    for job_id in job_ids:
        # Padveiligheid: alleen letters, cijfers, streepje en underscore. `_delete_job_files`
        # zoekt op `{job_id}*`; tot 0.40.2 kwam "*" hier door en wiste een beheerder daarmee
        # de hele uploadmap.
        if not _JOB_ID_RE.fullmatch(job_id or ""):
            skipped += 1
            continue
        if not _can_modify_job(job_id):
            skipped += 1
            continue
        try:
            if action == "archive":
                # v0.12.0: archiveer enkel bestaande studies (geen wees-markers)
                if not os.path.exists(
                        os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_results.json")):
                    skipped += 1
                    continue
                open(_archive_marker_path(job_id), "w").close()
                done += 1
            elif action == "unarchive":
                marker = _archive_marker_path(job_id)
                if os.path.exists(marker):
                    os.remove(marker)
                done += 1
            elif action == "delete":
                _deleted, _errors = _delete_job_files(job_id)
                # Gedeeltelijke fout (bestand niet te verwijderen) → tel als overgeslagen
                if _errors:
                    skipped += 1
                else:
                    done += 1
        except Exception as e:
            logger.error("Bulk-%s mislukt voor %s: %s", action, job_id, e)
            skipped += 1

    logger.info("Bulk-%s door %s: %d verwerkt, %d overgeslagen",
                action, current_user.username, done, skipped)

    msg_key = {"archive": "bulk_archived", "unarchive": "bulk_unarchived",
               "delete": "bulk_deleted"}[action]
    msg = f"{done} {get_translation(msg_key, lang)}"
    if skipped:
        msg += f" — {skipped} {get_translation('bulk_skipped', lang)}"
    flash(msg, "warning" if skipped else "success")

    # Behoud de archief-weergave bij delete/unarchive vanuit het archief
    show_archived = request.form.get("show_archived") == "1"
    return redirect(url_for("dashboard", archived="1") if show_archived
                    else url_for("dashboard"))


# ═══════════════════════════════════════════════════════════════
# v13.1: HER-ANALYSE
# ═══════════════════════════════════════════════════════════════

@app.route("/results/<job_id>/reanalyze")
@login_required
@job_access_required
def reanalyze_study(job_id):
    """
    Her-analyse van een bestaande studie.
    Zoekt het originele EDF-bestand, zet het in Redis,
    en stuurt door naar kanaalkeuze.
    """
    _require_job_access(job_id)
    upload_folder = app.config["UPLOAD_FOLDER"]
    lang = session.get("lang", "en")

    edf_path = resolve_edf_path(job_id, upload_folder)

    if not edf_path or not os.path.exists(edf_path):
        flash(get_translation("edf_not_found", lang), "danger")
        return redirect(request.referrer or url_for("dashboard"))

    # ── Zet filepath in Redis (zodat channel_select het vindt) ──
    redis_conn.set(f"{job_id}_filepath", edf_path, ex=7200)

    logger.info("Her-analyse gestart: %s → %s door %s",
                job_id, os.path.basename(edf_path), current_user.username)
    flash(get_translation("reanalyze_started", lang), "info")

    return redirect(url_for("channel_select", job_id=job_id))


@app.route("/results/<job_id>/edfplus")
@login_required
@job_access_required
def download_edfplus(job_id):
    """Download gescoord EDF+ bestand. Genereert on-the-fly als niet aanwezig."""
    _require_job_access(job_id)
    upload_folder = app.config["UPLOAD_FOLDER"]
    scored_path = os.path.join(upload_folder, f"{job_id}_scored.edf")

    from generate_edfplus import scored_extension

    # Ouder dan de resultaten (hypnogram of events gecorrigeerd) en de bron ligt er nog: dan
    # opnieuw maken. Tot 0.40.2 kreeg je het oude bestand zolang het bestond.
    _res_path = os.path.join(upload_folder, f"{job_id}_results.json")
    _verouderd = (os.path.exists(scored_path) and os.path.exists(_res_path)
                  and os.path.getmtime(scored_path) < os.path.getmtime(_res_path)
                  and bool(resolve_edf_path(job_id, upload_folder)))

    # Al beschikbaar? Direct download.
    if os.path.exists(scored_path) and not _verouderd:
        data = _load_results(job_id)
        pat_name = data.get("patient_info", {}).get("patient_name", "").replace(" ", "_") or job_id[:8]
        return send_file(
            scored_path, as_attachment=True,
            download_name=f"{pat_name}_scored{scored_extension(scored_path)}",
            mimetype="application/octet-stream",
        )

    # Niet aanwezig → genereer nu (v14: edfio is snel, <10s)
    lang = session.get("lang", "en")
    try:
        from generate_edfplus import generate_edfplus

        edf_path = resolve_edf_path(job_id, upload_folder)

        if not edf_path or not os.path.exists(edf_path):
            flash(get_translation("edf_not_found", lang), "danger")
            return redirect(url_for("show_results", job_id=job_id))

        # Laad resultaten en genereer
        results = _load_results(job_id)
        if not results:
            flash(get_translation("study_not_found", lang), "warning")
            return redirect(url_for("show_results", job_id=job_id))

        generate_edfplus(edf_path, results, scored_path)
        logger.info("EDF+ on-the-fly gegenereerd: %s", scored_path)

        pat_name = results.get("patient_info", {}).get("patient_name", "").replace(" ", "_") or job_id[:8]
        return send_file(
            scored_path, as_attachment=True,
            download_name=f"{pat_name}_scored{scored_extension(scored_path)}",
            mimetype="application/octet-stream",
        )

    except Exception as e:
        logger.error("EDF+ generatie mislukt: %s", e, exc_info=True)
        flash(get_translation("edfplus_failed", lang) + f": {e}", "danger")
        return redirect(url_for("show_results", job_id=job_id))


@app.route("/api/edfplus/<job_id>/status")
@login_required
@job_access_required
@csrf.exempt
def api_edfplus_status(job_id):
    """Check of EDF+ bestand beschikbaar is."""
    _require_job_access(job_id)
    edf_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_scored.edf")
    return jsonify({
        "ready": os.path.exists(edf_path),
        "job_id": job_id,
    })


# ═══════════════════════════════════════════════════════════════
# v13: CONCLUSIE / BESLUIT API
# ═══════════════════════════════════════════════════════════════

STANDARD_CONCLUSIONS = {
    "normal": {
        "nl": "Normaal polysomnogram. Geen aanwijzingen voor obstructief slaapapneusyndroom (OSAS). Normale slaaparchitectuur. Geen klinisch significante periodieke beenbewegingen.",
        "fr": "Polysomnogramme normal. Aucun signe de syndrome d'apnées obstructives du sommeil (SAOS). Architecture du sommeil normale. Pas de mouvements périodiques des jambes cliniquement significatifs.",
        "en": "Normal polysomnogram. No evidence of obstructive sleep apnea syndrome (OSAS). Normal sleep architecture. No clinically significant periodic limb movements.",
        "de": "Normales Polysomnogramm. Kein Hinweis auf ein obstruktives Schlafapnoe-Syndrom (OSAS). Normale Schlafarchitektur. Keine klinisch signifikanten periodischen Beinbewegungen.",
    },
    "mild_osas": {
        "nl": "Mild obstructief slaapapneusyndroom (mild OSAS). Behandelingssuggesties: positietherapie (vermijden rugligging), mandibulair repositieapparaat (MRA) overwegen, slaaphygiëne optimaliseren.",
        "fr": "Syndrome d'apnées obstructives du sommeil léger (SAOS léger). Suggestions thérapeutiques : thérapie positionnelle (éviter le décubitus dorsal), envisager une orthèse d'avancée mandibulaire (OAM), optimiser l'hygiène du sommeil.",
        "en": "Mild obstructive sleep apnea syndrome (mild OSAS). Treatment suggestions: positional therapy (avoid supine), consider mandibular advancement device (MAD), optimize sleep hygiene.",
        "de": "Leichtes obstruktives Schlafapnoe-Syndrom (leichtes OSAS). Therapievorschläge: Lagerungstherapie (Rückenlage vermeiden), Unterkieferprotrusionsschiene (UPS) erwägen, Schlafhygiene optimieren.",
    },
    "moderate_osas": {
        "nl": "Matig obstructief slaapapneusyndroom (matig OSAS). Behandelingssuggesties: CPAP-therapie aanbevolen (eerste keuze), alternatief mandibulair repositieapparaat (MRA) bij CPAP-intolerantie, positietherapie als adjuvante behandeling.",
        "fr": "Syndrome d'apnées obstructives du sommeil modéré (SAOS modéré). Suggestions thérapeutiques : CPAP recommandé (premier choix), alternative orthèse d'avancée mandibulaire (OAM) en cas d'intolérance à la CPAP, thérapie positionnelle en traitement adjuvant.",
        "en": "Moderate obstructive sleep apnea syndrome (moderate OSAS). Treatment suggestions: CPAP therapy recommended (first-line), mandibular advancement device (MAD) if CPAP-intolerant, positional therapy as adjunctive treatment.",
        "de": "Mittelschweres obstruktives Schlafapnoe-Syndrom (mittelschweres OSAS). Therapievorschläge: CPAP-Therapie empfohlen (Erstlinientherapie), alternativ Unterkieferprotrusionsschiene (UPS) bei CPAP-Unverträglichkeit, Lagerungstherapie als ergänzende Behandlung.",
    },
    "severe_osas": {
        "nl": "Ernstig obstructief slaapapneusyndroom (ernstig OSAS). Behandelingssuggesties: CPAP-therapie strikt aanbevolen (eerste keuze, dringend), bij ernstige desaturaties evaluatie voor zuurstoftherapie, KNO-evaluatie voor chirurgische opties bij anatomische obstructie.",
        "fr": "Syndrome d'apnées obstructives du sommeil sévère (SAOS sévère). Suggestions thérapeutiques : CPAP strictement recommandé (premier choix, urgent), évaluation pour oxygénothérapie en cas de désaturations sévères, évaluation ORL pour options chirurgicales en cas d'obstruction anatomique.",
        "en": "Severe obstructive sleep apnea syndrome (severe OSAS). Treatment suggestions: CPAP therapy strictly recommended (first-line, urgent), evaluate supplemental O2 for severe desaturations, ENT evaluation for surgical options with anatomical obstruction.",
        "de": "Schweres obstruktives Schlafapnoe-Syndrom (schweres OSAS). Therapievorschläge: CPAP-Therapie dringend empfohlen (Erstlinientherapie, eilig), bei schweren Entsättigungen Prüfung einer Sauerstofftherapie, HNO-Evaluation für chirurgische Optionen bei anatomischer Obstruktion.",
    },
    "plms": {
        "nl": "Klinisch significante periodieke beenbewegingen tijdens slaap (PLMS). Suggestie: IJzerstatus (ferritine) controleren. Bij ferritine < 75 µg/L: ijzersuppletie. Bij persisterende klachten: dopamine-agonist overwegen.",
        "fr": "Mouvements périodiques des jambes pendant le sommeil cliniquement significatifs (MPJS). Suggestion : contrôler le statut en fer (ferritine). Si ferritine < 75 µg/L : supplémentation en fer. En cas de plaintes persistantes : envisager un agoniste dopaminergique.",
        "en": "Clinically significant periodic limb movements during sleep (PLMS). Suggestion: check iron status (ferritin). If ferritin < 75 µg/L: iron supplementation. If persistent symptoms: consider dopamine agonist.",
        "de": "Klinisch signifikante periodische Beinbewegungen im Schlaf (PLMS). Empfehlung: Eisenstatus (Ferritin) überprüfen. Bei Ferritin < 75 µg/L: Eisensubstitution. Bei persistierenden Beschwerden: Dopamin-Agonist erwägen.",
    },
    "insomnia": {
        "nl": "Aanwijzingen voor insomnie. Verminderde slaapkwaliteit. Suggestie: Cognitieve gedragstherapie voor insomnie (CGT-i) is eerste keuze. Evaluatie slaaphygiëne. Medicamenteuze behandeling enkel op korte termijn.",
        "fr": "Signes d'insomnie. Qualité de sommeil réduite. Suggestion : la thérapie cognitivo-comportementale de l'insomnie (TCC-i) est le premier choix. Évaluation de l'hygiène du sommeil. Traitement médicamenteux uniquement à court terme.",
        "en": "Indicators of insomnia. Reduced sleep quality. Suggestion: Cognitive behavioral therapy for insomnia (CBT-I) is first-line. Sleep hygiene evaluation. Pharmacotherapy only short-term.",
        "de": "Hinweise auf Insomnie. Verminderte Schlafqualität. Empfehlung: Kognitive Verhaltenstherapie bei Insomnie (KVT-I) ist Erstlinientherapie. Beurteilung der Schlafhygiene. Medikamentöse Behandlung nur kurzfristig.",
    },
    "weight_loss": {
        "nl": "Gewichtsreductie sterk aanbevolen. Vermagering kan de ernst van OSAS significant verminderen.",
        "fr": "Perte de poids fortement recommandée. La perte de poids peut réduire significativement la sévérité du SAOS.",
        "en": "Weight reduction strongly recommended. Weight loss can significantly reduce OSAS severity.",
        "de": "Gewichtsreduktion dringend empfohlen. Eine Gewichtsabnahme kann die Schwere des OSAS signifikant verringern.",
    },
}


def _applicable_conclusions(data: dict) -> list:
    """Welke standaardbesluiten als voorstel in het conclusieveld komen.

    Een waarde die er niet is, is geen nul. Tot 0.40.2 werd een AHI die niet berekend kon
    worden (of een mislukte ademhalingsstap) hier 0, en kreeg de arts "Normaal polysomnogram.
    Geen aanwijzingen voor OSAS" voorgesteld. Een polygrafie heeft geen slaapefficiëntie en geen
    TST; die werden ook 0, zodat elk polygrafievoorstel met "aanwijzingen voor insomnie" eindigde.
    """
    pat = data.get("patient_info") or {}
    pneumo = data.get("pneumo") or {}
    stats = (data.get("sleep_statistics") or {}).get("stats") or {}
    resp = pneumo.get("respiratory") or {}
    rsum = resp.get("summary") or {}
    plm_sum = (pneumo.get("plm") or {}).get("summary") or {}

    def _getal(w):
        try:
            return float(str(w).replace("%", "").replace(",", "."))
        except (TypeError, ValueError):
            return None

    ahi = None if resp.get("success") is False else _getal(rsum.get("ahi_total"))
    plmi = _getal(plm_sum.get("plm_index")) or 0.0
    se, tst = _getal(stats.get("SE")), _getal(stats.get("TST"))
    geen_staging = bool(data.get("is_polygraphy")) or se is None or tst is None

    # De standaardbesluiten over OSAS horen bij een diagnostische nacht met overwegend
    # obstructieve events. Tot 0.40.6 keek dit alleen naar de AHI: een nacht met 94 % centrale
    # apneus kreeg "obstructief slaapapneusyndroom … CPAP eerste keuze", en een split-night of
    # titratie kreeg het voorstel op het nachtgemiddelde of de residuele AHI.
    from generate_pdf_report import _is_central_dominant
    from study_type import is_titration
    obstructief_beeld = not (_is_central_dominant(rsum) or split_state(pneumo) is not None
                             or is_titration(data.get("study_type")))

    applicable = []
    if ahi is not None and obstructief_beeld:
        if ahi < 5 and plmi < 15 and not geen_staging and se >= 85:
            applicable.append("normal")
        if 5 <= ahi < 15:
            applicable.append("mild_osas")
        if 15 <= ahi < 30:
            applicable.append("moderate_osas")
        if ahi >= 30:
            applicable.append("severe_osas")
    if plmi >= 15:
        applicable.append("plms")
    if not geen_staging and (se < 85 or tst < 360):
        applicable.append("insomnia")

    bmi = _getal(pat.get("bmi"))
    if bmi and bmi > 28 and ahi is not None and ahi >= 5 and obstructief_beeld:
        applicable.append("weight_loss")
    return applicable


def _conclusion_metrics(data: dict) -> dict:
    """De getallen naast het conclusievoorstel; None waar er geen waarde is (geen nul)."""
    pneumo = data.get("pneumo") or {}
    stats = (data.get("sleep_statistics") or {}).get("stats") or {}
    rsum = (pneumo.get("respiratory") or {}).get("summary") or {}
    plm_sum = (pneumo.get("plm") or {}).get("summary") or {}

    def _r(w, n=1):
        try:
            return round(float(str(w).replace("%", "").replace(",", ".")), n)
        except (TypeError, ValueError):
            return None

    return {"ahi": _r(rsum.get("ahi_total")), "oahi": _r(rsum.get("oahi")),
            "plmi": _r(plm_sum.get("plm_index")), "se": _r(stats.get("SE")),
            "tst": _r(stats.get("TST"), 0),
            "bmi": _r((data.get("patient_info") or {}).get("bmi"))}


def _review_hypnogram(data: dict):
    """Het hypnogram voor de eventcontrole, of None.

    Tot 0.40.2 las de route `data["timeline"]`, een sleutel die niet bestaat: de panelen
    kregen nooit een slaapstadium mee.
    """
    hypno = (data.get("staging") or {}).get("hypnogram")
    if not hypno:
        hypno = [ep.get("stage", "W") for ep in timeline_of(data)]
    return list(hypno) or None


def _analysis_channels(job_id: str, upload_folder: str, results: dict) -> tuple:
    """EEG, EOG en kin-EMG waarmee de klinische analyse draaide: jobconfig, anders `meta`."""
    cfg = {}
    try:
        with open(os.path.join(upload_folder, f"{job_id}_config.json")) as f:
            cfg = json.load(f) or {}
    except (OSError, ValueError):
        cfg = {}
    meta = results.get("meta") or {}
    return (cfg.get("eeg_ch") or meta.get("eeg_channel"),
            cfg.get("eog_ch") or meta.get("eog_channel"),
            cfg.get("emg_ch") or meta.get("emg_channel"))


@app.route("/api/results/<job_id>/conclusion")
@login_required
@job_access_required
@csrf.exempt
def api_get_conclusion(job_id):
    """Haal conclusie-data op: auto-suggestie + huidige manuele tekst."""
    data = _load_results(job_id)
    lang = session.get("lang", "en")

    applicable = _applicable_conclusions(data)

    # Het voorstel is de beschrijvende zin van het verslag (syndroom, split-night, polygrafie),
    # zonder behandeladvies. De standaardbesluiten blijven als keuze naast het tekstvak staan.
    from generate_pdf_report import descriptive_conclusion
    auto_conclusion = descriptive_conclusion(data, lang)

    # Check of er een manuele conclusie opgeslagen is
    conclusion_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_conclusion.json")
    manual_conclusion = ""
    if os.path.exists(conclusion_path):
        with open(conclusion_path) as f:
            cdata = json.load(f)
        manual_conclusion = cdata.get("conclusion", "")

    # Alle standaardbesluiten voor de dropdown
    all_standards = {}
    for key, texts in STANDARD_CONCLUSIONS.items():
        all_standards[key] = texts.get(lang, texts["en"])

    return jsonify({
        "auto_conclusion": auto_conclusion,
        "manual_conclusion": manual_conclusion,
        "applicable": applicable,
        "all_standards": all_standards,
        "metrics": _conclusion_metrics(data),
    })


@app.route("/api/results/<job_id>/conclusion", methods=["POST"])
@login_required
@job_access_required
@csrf.exempt
def api_save_conclusion(job_id):
    """Sla manuele conclusie op en regenereer PDF."""
    if _job_busy(job_id):
        return _busy_response()
    req = request.get_json(force=True)
    conclusion_text = req.get("conclusion", "").strip()

    # Sla conclusie op
    conclusion_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_conclusion.json")
    write_json_atomic(conclusion_path, {
            "conclusion": conclusion_text,
            "saved_by": current_user.username,
            "saved_at": datetime.utcnow().isoformat(),
        }, indent=2)

    # Update results JSON met conclusie
    result_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_results.json")
    with job_lock(app.config["UPLOAD_FOLDER"], job_id):
        if os.path.exists(result_path):
            with open(result_path) as f:
                data = json.load(f)
            if "patient_info" not in data:
                data["patient_info"] = {}
            data["patient_info"]["diagnosis"] = conclusion_text
            write_json_atomic(result_path, data, indent=2, default=str)

    # Regenereer PDF
    try:
        from generate_pdf_report import generate_pdf_report
        pdf_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_rapport.pdf")
        generate_pdf_report(data, pdf_path, lang=_report_lang(job_id, data))
        return jsonify({"status": "ok", "pdf_regenerated": True})
    except Exception as e:
        logger.error(f"PDF regeneratie mislukt: {e}")
        return jsonify({"status": "ok", "pdf_regenerated": False, "error": str(e)})


# ═══════════════════════════════════════════════════════════════
# v14: RAPPORT EDITOR
# ═══════════════════════════════════════════════════════════════

@app.route("/results/<job_id>/edit")
@login_required
@job_access_required
def edit_report(job_id):
    """Rapport-editor pagina."""
    _require_job_access(job_id)
    return render_template("report_editor.html", job_id=job_id)


@app.route("/api/results/<job_id>/report")
@login_required
@job_access_required
@csrf.exempt
def api_get_report(job_id):
    """Haal alle bewerkbare rapportgegevens op."""
    _require_job_access(job_id)
    data = _load_results(job_id)
    # v0.8.11: site config meegeven voor header-velden defaults
    site_cfg = {}
    try:
        for p in [os.path.join(os.path.dirname(__file__), "..", "config.json"), "config.json"]:
            if os.path.exists(p):
                with open(p) as f:
                    site_cfg = json.load(f).get("site", {})
                break
    except Exception:
        pass
    return jsonify({
        "patient_info": data.get("patient_info", {}),
        "site_config": site_cfg,
        "job_id": job_id,
    })


@app.route("/api/results/<job_id>/report", methods=["POST"])
@login_required
@job_access_required
@csrf.exempt
def api_save_report(job_id):
    """
    Sla alle rapportgegevens op, update results JSON,
    regenereer PDF en EDF+.
    """
    _require_job_access(job_id)
    if _job_busy(job_id):
        return _busy_response()
    req = request.get_json(force=True)
    upload_folder = app.config["UPLOAD_FOLDER"]
    result_path = os.path.join(upload_folder, f"{job_id}_results.json")

    if not os.path.exists(result_path):
        return jsonify({"status": "error", "error": "Results niet gevonden"}), 404

    try:
        with job_lock(upload_folder, job_id):
            with open(result_path) as f:
                data = json.load(f)

            # Update patient_info
            new_pat = req.get("patient_info", {})
            if "patient_info" not in data:
                data["patient_info"] = {}
            for key in ("patient_name", "patient_firstname", "patient_id",
                         "dob", "sex", "bmi", "weight_kg", "height_cm",
                         "diagnosis", "comments", "scorer", "institution",
                         # v0.8.11: verificatie + header
                         "verified_role", "verified_by", "verified_date",
                         "report_header_name", "report_header_address",
                         "report_header_phone",
                         # v0.8.37: klinische velden
                         "ess", "indication", "referring_physician"):
                if key in new_pat:
                    data["patient_info"][key] = new_pat[key]

            # Logo opslaan: alleen PNG of JPEG, hoogstens 1 MB, onder een vaste naam buiten
            # /static (zie report_logo.py). De naam die de browser meestuurt wordt niet gebruikt.
            logo_b64 = req.get("logo_base64")
            if logo_b64:
                try:
                    import base64
                    if "," in logo_b64:
                        logo_b64 = logo_b64.split(",", 1)[1]
                    data["patient_info"]["report_logo_path"] = save_report_logo(
                        job_id, base64.b64decode(logo_b64), app.config["UPLOAD_FOLDER"])
                    logger.info("Logo opgeslagen voor %s", job_id)
                except Exception as e:
                    logger.warning("Logo opslaan mislukt: %s", e)

            # Sla ook conclusie apart op (backward compatible)
            conclusion_text = new_pat.get("diagnosis", "").strip()
            conclusion_path = os.path.join(upload_folder, f"{job_id}_conclusion.json")
            write_json_atomic(conclusion_path, {
                    "conclusion": conclusion_text,
                    "saved_by": current_user.username,
                    "saved_at": datetime.utcnow().isoformat(),
                }, indent=2)

            # Sla results JSON op
            write_json_atomic(result_path, data, indent=2, default=str)

        logger.info("Rapport bijgewerkt: %s door %s", job_id, current_user.username)

        # Regenereer PDF
        pdf_ok = False
        try:
            from generate_pdf_report import generate_pdf_report
            pdf_path = os.path.join(upload_folder, f"{job_id}_rapport.pdf")
            generate_pdf_report(data, pdf_path, lang=_report_lang(job_id, data))
            pdf_ok = True
        except Exception as e:
            logger.error("PDF regeneratie mislukt: %s", e)

        # Regenereer EDF+ (snel met edfio)
        edfplus_ok = False
        try:
            from generate_edfplus import generate_edfplus
            # Het bronbestand heet niet naar de job: tot 0.40.5 zocht dit op `{job_id}*.edf`,
            # vond niets, en bleef de EDF+ na elke wijziging de oude.
            edf_path = resolve_edf_path(job_id, upload_folder)
            if edf_path:
                scored_path = os.path.join(upload_folder, f"{job_id}_scored.edf")
                generate_edfplus(edf_path, data, scored_path)
                edfplus_ok = True
        except Exception as e:
            logger.warning("EDF+ regeneratie overgeslagen: %s", e)

        return jsonify({
            "status": "ok",
            "pdf_regenerated": pdf_ok,
            "edfplus_regenerated": edfplus_ok,
        })

    except Exception as e:
        logger.error("Rapport opslaan mislukt: %s", e, exc_info=True)
        return jsonify({"status": "error", "error": str(e)}), 500


@app.route("/api/results/<job_id>/pneumo")
@login_required
@job_access_required
@csrf.exempt
def api_pneumo_results(job_id):
    """JSON API — enkel pneumologische analyseresultaten."""
    _require_job_access(job_id)
    data = _load_results(job_id)
    return jsonify(data.get("pneumo", {}))


@app.route("/api/results/<job_id>/channels")
@login_required
@job_access_required
@csrf.exempt
def api_detected_channels(job_id):
    """
    Geeft auto-gedetecteerde respiratoire kanalen terug voor een job.
    Bruikbaar voor UI-feedback na kanaalkeuze.
    """
    _require_job_access(job_id)
    data     = _load_results(job_id)
    pneumo   = data.get("pneumo", {})
    channels = pneumo.get("meta", {}).get("channels_used", {})
    avail    = pneumo.get("channel_availability", {})
    return jsonify({"channels_used": channels, "availability": avail})


@app.route("/api/results/<job_id>")
@login_required
@job_access_required
@csrf.exempt
def api_results(job_id):
    """JSON API — volledige analyseresultaten."""
    _require_job_access(job_id)
    return jsonify(_load_results(job_id))


# ═══════════════════════════════════════════════════════════════
# OVERIGE ROUTES
# ═══════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════
# DASHBOARD  (v9.1)
# ═══════════════════════════════════════════════════════════════


# ─── v0.8.39: Dashboard severity helpers ──────────────────
def _extract_signal_quality(data: dict) -> dict:
    """
    v0.8.41: Extract signal quality badge info from psgscoring output.

    Returns dict with:
      - level:   'ok' | 'warning' | 'danger' | 'unknown'
      - label:   short label for badge ('OK', 'Abdomen-only', 'Failed', etc.)
      - tooltip: detailed clinical explanation

    Fallback to {'level': 'unknown', 'label': '—'} if signal_quality absent
    (older analyses before v0.2.96 bundled psgscoring).
    """
    sq = data.get("pneumo", {}).get("signal_quality")
    if sq is None:
        return {"level": "unknown", "label": "—", "tooltip": ""}

    mode     = sq.get("recommended_mode", "bilateral")
    reliable = sq.get("classification_reliable", True)
    working  = sq.get("working_channel")
    warnings = sq.get("warnings", [])
    tooltip  = warnings[0] if warnings else ""

    if reliable and mode == "bilateral":
        return {"level": "ok", "label": "OK",
                "tooltip": "RIP channels functioning normally"}
    elif mode == "bilateral":
        return {"level": "warning", "label": "Weak", "tooltip": tooltip}
    elif mode == "single-channel":
        label = f"{working.capitalize()}-only" if working else "Single-ch"
        return {"level": "warning", "label": label, "tooltip": tooltip}
    else:  # unreliable
        return {"level": "danger", "label": "Failed", "tooltip": tooltip}


def _severity_class_ahi_odi(value):
    """AASM-style severity class for AHI or ODI_3%."""
    if value is None or value == '':
        return 'secondary'
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 'secondary'
    if v < 5:   return 'success'
    if v < 15:  return 'warning'
    if v < 30:  return 'orange'
    return 'danger'


def _severity_class_plmi(value):
    """PLMI severity class."""
    if value is None or value == '':
        return 'secondary'
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 'secondary'
    if v < 5:   return 'success'
    if v < 15:  return 'warning'
    if v < 50:  return 'orange'
    return 'danger'


# De A/B/C-robuustheidsgraad is hier weggehaald (2026-08-06).
#
# Hij telde hoeveel van `strict`, `standard` en `sensitive` dezelfde
# ernstklasse gaven, en veronderstelde daarmee dat die drie een ordening
# vormen: strict <= standard <= sensitive. Die ordening bestaat niet. Gemeten
# op PSG-IPA met een manueel hypnogram geeft `sensitive` op 5 van de 5
# opnames MINDER events dan `standard`, en `strict` op 2 van de 5 MEER
# (SN2: 17,1 tegen 9,3). De oorzaak is aanwijsbaar: `strict` draait met
# breath_level_detection=False, en `sensitive` draagt flow_smoothing_s=5.0 —
# dezelfde parameter die in v0.2.8 uit de standaard verdween omdat hij op
# SN1 +54 valse hypopnees veroorzaakte. De namen beschrijven de bedoeling,
# niet het gedrag.
#
# Uit het PDF-rapport was hij al verdwenen (v0.15.0). Hij bleef staan in de
# studielijst en in de FHIR-export — precies de twee plekken waar niemand hem
# kan wegen. Een gekleurd A/B/C-bolletje leest als een kwaliteitsoordeel.
#
# psgscoring blijft het veld berekenen; wie het wil gebruiken kan het uit
# `pneumo.ahi_interval` halen. Het AHI-interval zelf blijft wel staan in de
# FHIR-conclusie: dat is min/max van drie getallen en veronderstelt geen
# ordening.


_DASH_VERSIE = 1          # ophogen wanneer de velden van een overzichtsrij veranderen
_DASH_PER_PAGINA = 50


def _dash_rij(job_id: str, data: dict) -> dict:
    """Eén rij van het overzicht, alleen uit results.json (wat in de cache mag)."""
    pat    = data.get("patient_info", {})
    meta   = data.get("meta", {})
    stats  = data.get("sleep_statistics", {}).get("stats", {})
    rsum   = data.get("pneumo", {}).get("respiratory", {}).get("summary", {})
    ssum   = data.get("pneumo", {}).get("spo2", {}).get("summary", {})
    lsum   = data.get("pneumo", {}).get("plm", {}).get("summary", {})
    scorer = pat.get("scorer", "")

    ahi = rsum.get("ahi_total")
    try:
        ahi_f = float(ahi)
        sev_cls = "success" if ahi_f < 5 else \
                  "warning" if ahi_f < 15 else \
                  "orange"  if ahi_f < 30 else "danger"
    except Exception:
        ahi_f = None; sev_cls = "secondary"

    # ── Split-night: één AHI is hier misleidend ────
    # De lijst toont per studie één getal. Op een split-night middelt
    # dat de diagnostische uren met de titratie-uren, en juist het
    # eerste deel draagt de diagnose. Toon dan beide helften in plaats
    # van het gemiddelde; de ernstkleur volgt het deel ZONDER therapie.
    _sn_d  = (data.get("pneumo", {}) or {}).get("split_night") or {}
    _seg_d = _sn_d.get("segments") or {}
    split_detected = bool(_sn_d.get("detected") and _seg_d)
    ahi_diag = ahi_ther = None
    ahi_diag_sev = None
    if split_detected:
        def _seg_ahi(naam):
            _sg = _seg_d.get(naam) or {}
            _v = (_sg.get("ahi_incl_uncertain")
                  if (_sg.get("uncertain_fraction") or 0) >= 0.20
                  else _sg.get("ahi"))
            try:
                return float(_v) if _v is not None else None
            except (TypeError, ValueError):
                return None
        ahi_diag, ahi_ther = _seg_ahi("diagnostic"), _seg_ahi("therapeutic")
        if ahi_diag is None:
            split_detected = False
        else:
            sev_cls = "success" if ahi_diag < 5 else \
                      "warning" if ahi_diag < 15 else \
                      "orange"  if ahi_diag < 30 else "danger"
            # De ernstwoord-string die de balk kleurt hoort bij het
            # DIAGNOSTISCHE deel; `rsum["severity"]` slaat op de hele
            # nacht en zou hier de verkeerde klasse tonen.
            ahi_diag_sev = ("normal" if ahi_diag < 5 else
                            "mild"   if ahi_diag < 15 else
                            "moderate" if ahi_diag < 30 else "severe")
    # ── v0.8.39: ODI + PLMi ────────────────────────
    # ODI_3% (confirmed key: pneumo.spo2.summary.odi_3pct)
    odi_val = ssum.get("odi_3pct")
    try:
        odi_f = float(odi_val) if odi_val is not None else None
    except (TypeError, ValueError):
        odi_f = None
    odi_display = f"{odi_f:.1f}" if odi_f is not None else "—"
    odi_cls = _severity_class_ahi_odi(odi_f)

    # PLMi (confirmed key: pneumo.plm.summary.plm_index)
    plmi_val = lsum.get("plm_index")
    try:
        plmi_f = float(plmi_val) if plmi_val is not None else None
    except (TypeError, ValueError):
        plmi_f = None
    plmi_display = f"{plmi_f:.1f}" if plmi_f is not None else "—"
    plmi_cls = _severity_class_plmi(plmi_f)

    # ── v0.8.41: Signal quality badge ──────────────
    sq_info    = _extract_signal_quality(data)
    sq_level   = sq_info["level"]
    sq_label   = sq_info["label"]
    sq_tooltip = sq_info["tooltip"]

    return {
        "job_id":            job_id,
        "patient_name":      pat.get("patient_name", "—"),
        "patient_firstname": pat.get("patient_firstname", ""),
        "patient_id":        pat.get("patient_id", "—"),
        "dob":               pat.get("dob", "—"),
        "duration_min":      meta.get("duration_min", "—"),
        "tst":               stats.get("TST", "—"),
        "se":                stats.get("SE", "—"),
        "ahi":               f"{ahi_f:.1f}" if ahi_f is not None else "—",
        "ahi_sev":           rsum.get("severity", "—"),
        "split_night":       split_detected,
        "ahi_diag":          f"{ahi_diag:.1f}" if ahi_diag is not None else "—",
        "ahi_ther":          f"{ahi_ther:.1f}" if ahi_ther is not None else "—",
        "ahi_diag_sev":      ahi_diag_sev or "—",
        "sev_cls":           sev_cls,
        # v0.18.3: uit de losse geschiedenislijst hierheen. Die lijst
        # toonde dezelfde studies met net andere kolommen, dus je moest
        # weten in welke van de twee views je moest kijken.
        "oahi":              _fmt1(rsum.get("oahi")),
        "central":           _fmt1(rsum.get("central_index")),
        "sas_type":          _sas_type(rsum.get("ahi_total"),
                                       rsum.get("central_index")),
        "eeg_ch":            meta.get("eeg_channel", "—"),
        "scorer":            scorer or "—",
        "status":            "klaar",
        # v0.8.39: ODI / PLMi
        "odi":      odi_display,
        "odi_cls":  odi_cls,
        "plmi":     plmi_display,
        "plmi_cls": plmi_cls,
        # v0.8.41: Signal quality badge
        "sq_level":   sq_level,
        "sq_label":   sq_label,
        "sq_tooltip": sq_tooltip,
    }


def _dash_samenvatting(job_id: str, jf: str) -> dict | None:
    """Overzichtsrij + site/eigenaar uit `<job>_dash.json`; opnieuw opgebouwd zodra results.json
    van grootte of wijzigingstijd verandert. Zo leest het overzicht een paar honderd bytes per
    studie in plaats van het volledige results.json (mediaan 6,5 MB; 269 studies = 1,8 GB, 15 s)."""
    try:
        st = os.stat(jf)
    except OSError:
        return None
    sleutel = [_DASH_VERSIE, st.st_size, st.st_mtime_ns]
    cache = jf[: -len("_results.json")] + "_dash.json"
    try:
        with open(cache) as f:
            c = json.load(f)
        if c.get("sleutel") == sleutel:
            return c
    except (OSError, ValueError):
        pass
    try:
        with open(jf) as f:
            data = json.load(f)
        c = {"sleutel": sleutel, "site_id": data.get("site_id"), "owner": data.get("owner_username", ""),
             "rij": _dash_rij(job_id, data)}
    except Exception as e:  # noqa: BLE001 — één kapotte studie mag het overzicht niet breken
        logger.warning(f"Dashboard: {jf}: {e}")
        return None
    try:
        tmp = f"{cache}.{os.getpid()}.tmp"
        write_json_atomic(tmp, c)
        os.replace(tmp, cache)
    except OSError as e:
        logger.warning(f"Dashboard-cache niet geschreven ({cache}): {e}")
    return c


def _dash_zichtbaar(site_id, owner: str) -> bool:
    """Toegang tot een studie in het overzicht (sinds v0.8.11): admin alles; studies zonder site_id
    alleen voor admin en de eigenaar; anders de eigen site of de eigen studie."""
    if current_user.role == "admin":
        return True
    if site_id is None:
        return owner == current_user.username
    if current_user.site_id is not None and int(site_id) == current_user.site_id:
        return True
    return owner == current_user.username


@app.route("/dashboard")
@login_required
def dashboard():
    """Patiëntenoverzicht — gefilterd op rol, per 50, zoeken over alle studies (v0.39.4)."""
    import glob
    from datetime import datetime as _dt
    upload_folder = app.config["UPLOAD_FOLDER"]
    show_archived = request.args.get("archived") == "1"
    q = (request.args.get("q") or "").strip()
    all_files = sorted(glob.glob(os.path.join(upload_folder, "*_results.json")), key=os.path.getmtime, reverse=True)

    zichtbaar = []          # (job_id, jf, samenvatting) die deze gebruiker mag zien
    for jf in all_files:
        job_id = os.path.basename(jf)[: -len("_results.json")]
        c = _dash_samenvatting(job_id, jf)
        if c and _dash_zichtbaar(c.get("site_id"), c.get("owner") or ""):
            zichtbaar.append((job_id, jf, c))
    n_archived = sum(1 for job_id, _jf, _c in zichtbaar if _is_archived(job_id))
    lijst = [t for t in zichtbaar if _is_archived(t[0]) == show_archived]
    if q:
        ql = q.casefold()
        def _past(t):
            r = t[2]["rij"]
            hooiberg = " ".join(str(r.get(k, "")) for k in ("patient_name", "patient_firstname", "patient_id", "dob", "scorer"))
            datum = _dt.fromtimestamp(os.path.getmtime(t[1])).strftime("%d-%m-%Y")
            return ql in f"{hooiberg} {datum} {t[0]}".casefold()
        lijst = [t for t in lijst if _past(t)]

    totaal = len(lijst)
    n_osa = sum(1 for t in lijst if t[2]["rij"].get("sev_cls") in ("warning", "orange", "danger"))
    n_paginas = max(1, -(-totaal // _DASH_PER_PAGINA))
    pagina = min(max(1, request.args.get("p", default=1, type=int) or 1), n_paginas)
    stuk = lijst[(pagina - 1) * _DASH_PER_PAGINA: pagina * _DASH_PER_PAGINA]

    studies = []
    for job_id, jf, c in stuk:
        r = dict(c["rij"])
        r.update(
            date=_dt.fromtimestamp(os.path.getmtime(jf)).strftime("%d-%m-%Y %H:%M"),
            archived=show_archived,
            has_pdf=os.path.exists(os.path.join(upload_folder, f"{job_id}_rapport.pdf")),
            has_psg=os.path.exists(os.path.join(upload_folder, f"{job_id}_rapport.pdf")),
            has_excel=os.path.exists(os.path.join(upload_folder, f"{job_id}_rapport.xlsx")),
            has_edfplus=os.path.exists(os.path.join(upload_folder, f"{job_id}_scored.edf")),
        )
        studies.append(r)

    sites = Site.query.order_by(Site.name).all() if current_user.is_admin else []
    return render_template("dashboard.html", studies=studies, total=totaal, n_klaar=totaal, n_osa=n_osa,
                           pagina=pagina, n_paginas=n_paginas, per_pagina=_DASH_PER_PAGINA, q=q,
                           sites=sites,
                           show_archived=show_archived,      # v0.12.0
                           n_archived=n_archived,
                           can_bulk=current_user.is_site_manager)


# ═══════════════════════════════════════════════════════════════
# FHIR R4 EXPORT  (v9.0)
# ═══════════════════════════════════════════════════════════════

@app.route("/results/<job_id>/fhir")
@login_required
@job_access_required
def download_fhir(job_id):
    """FHIR R4 DiagnosticReport export als JSON."""
    _require_job_access(job_id)
    try:
        from fhir_export import results_to_fhir
        data     = _load_results(job_id)
        site_cfg = current_user.site_config or {}
        fhir     = results_to_fhir(data, job_id, site_cfg)
        resp     = jsonify(fhir)
        resp.headers["Content-Disposition"] = (
            f"attachment; filename=fhir_{job_id[:8]}.json")
        return resp
    except Exception as e:
        logger.error(f"FHIR export mislukt voor {job_id}: {e}", exc_info=True)
        abort(500, description=f"FHIR export mislukt: {e}")


# ═══════════════════════════════════════════════════════════════
# MANUELE SCORER v10 (epoch-per-epoch)
# ═══════════════════════════════════════════════════════════════

@app.route("/score/<job_id>")
@login_required
@job_access_required
def score_editor(job_id):
    """De oude epoch-editor (v10). Zijn script `scorer_v10.js` bestaat niet meer: de pagina
    opende zonder editor. De gecombineerde editor doet hetzelfde, mét signalen."""
    return redirect(url_for("score_v12", job_id=job_id))


@app.route("/score_v12/<job_id>")
@login_required
@job_access_required
def score_v12(job_id):
    """Gecombineerde scorer + EDF-viewer + event-overlay (v12)."""
    _require_job_access(job_id)
    data = _load_results(job_id)
    pat  = data.get("patient_info", {})
    tl   = timeline_of(data)
    hypno = data.get("staging", {}).get("hypnogram", [])
    if not hypno and tl:
        hypno = [ep.get("stage", "W") for ep in tl]
    corr_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_corrections.json")
    active_hypno = hypno
    if os.path.exists(corr_path):
        with open(corr_path) as f:
            active_hypno = json.load(f).get("hypnogram", hypno)

    try:
        from event_api import _calc_stats, _get_tst_hours, load_events
        events    = load_events(job_id, app.config["UPLOAD_FOLDER"])
        tst_h     = _get_tst_hours(job_id, app.config["UPLOAD_FOLDER"])
        ev_stats  = _calc_stats(events, tst_h)
    except Exception:
        events = []; ev_stats = {}

    from collections import Counter
    ev_counts = Counter(e.get("type") for e in events)
    rsum      = data.get("pneumo", {}).get("respiratory", {}).get("summary", {})
    stats     = data.get("sleep_statistics", {}).get("stats", {})
    n         = len(active_hypno)

    return render_template("scorer_v12.html",
        job_id        = job_id,
        ai_stages     = hypno,
        active_stages = active_hypno,
        n_epochs      = n,
        duration_h    = f"{n*30/3600:.1f}" if n else "—",
        patient_name  = " ".join(filter(None,[
            pat.get("patient_name",""), pat.get("patient_firstname","")])) or None,
        stats         = stats,
        ahi           = rsum.get("ahi_total"),
        oahi          = rsum.get("oahi"),
        event_counts  = dict(ev_counts))


@app.route("/api/scoring/<job_id>/save", methods=["POST"])
@login_required
@job_access_required
@csrf.exempt
def api_save_scoring(job_id):
    """Sla manuele hypnogram-correcties op en start herberekening."""
    if _job_busy(job_id):
        return _busy_response()
    try:
        payload     = request.get_json(force=True)
        hypnogram   = payload.get("hypnogram", [])
        corrections = payload.get("corrections", {})
        n_changes   = int(payload.get("n_changes", 0))
        if not hypnogram:
            return jsonify({"success": False, "error": "Geen hypnogram data"}), 400
        valid = {"W","N1","N2","N3","R"}
        for s in hypnogram:
            if s not in valid:
                return jsonify({"success": False, "error": f"Ongeldig stadium: {s}"}), 400
        corr_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{job_id}_corrections.json")
        write_json_atomic(corr_path, {
                "hypnogram":   hypnogram,
                "corrections": corrections,
                "n_changes":   n_changes,
                "scorer":      current_user.username,
                "saved_at":    datetime.utcnow().isoformat(),
            }, indent=2)
        try:
            rq_job = queue.enqueue("tasks.regenerate_with_corrections",
                args=(job_id,),
                # De analyse draait opnieuw op het gecorrigeerde hypnogram: zelfde tijdslimiet.
                job_timeout=int(_cfg("JOB_TIMEOUT_SECONDS", 900)), result_ttl=86400)
            redis_conn.set(f"{job_id}_regen_rq", rq_job.id, ex=86400)
        except Exception as e:
            return jsonify({"success": True,
                            "warning": f"Opgeslagen maar herberekening mislukt: {e}",
                            "n_changes": n_changes})
        return jsonify({"success": True, "n_changes": n_changes, "rq_id": rq_job.id})
    except Exception as e:
        logger.error(f"api_save_scoring {job_id}: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/scoring/<job_id>/status")
@login_required
@job_access_required
@csrf.exempt
def api_scoring_status(job_id):
    try:
        rq_id_b = redis_conn.get(f"{job_id}_regen_rq")
        if not rq_id_b:
            return jsonify({"status": "none", "done": False})
        rq_id  = rq_id_b.decode() if isinstance(rq_id_b, bytes) else rq_id_b
        job    = RQJob.fetch(rq_id, connection=redis_conn)
        status = str(job.get_status())
        return jsonify({"status": status, "done": status=="finished", "failed": status=="failed"})
    except NoSuchJobError:
        return jsonify({"status": "finished", "done": True})
    except Exception as e:
        return jsonify({"status": "error", "error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════
# EDF API  (v11 + v12)
# ═══════════════════════════════════════════════════════════════

@app.route("/api/edf/<job_id>/info")
@login_required
@job_access_required
@csrf.exempt
def api_edf_info(job_id):
    _require_job_access(job_id)
    try:
        from edf_api import edf_info
        return jsonify(edf_info(job_id, app.config["UPLOAD_FOLDER"]))
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        logger.error(f"api_edf_info {job_id}: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route("/api/edf/<job_id>/epoch/<int:epoch_idx>")
@login_required
@job_access_required
@csrf.exempt
def api_edf_epoch(job_id, epoch_idx):
    _require_job_access(job_id)
    try:
        from edf_api import edf_epoch
        channels_param = request.args.get("channels")
        channels = channels_param.split(",") if channels_param else None
        return jsonify(edf_epoch(job_id, epoch_idx,
                                 app.config["UPLOAD_FOLDER"], channels))
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except IndexError as e:
        return jsonify({"error": str(e)}), 416
    except Exception as e:
        logger.error(f"api_edf_epoch {job_id}/{epoch_idx}: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@app.route("/api/edf/<job_id>/epochs/<int:start>/<int:end>")
@login_required
@job_access_required
@csrf.exempt
def api_edf_epochs(job_id, start, end):
    _require_job_access(job_id)
    try:
        from edf_api import edf_multi_epoch
        channels_param = request.args.get("channels")
        channels = channels_param.split(",") if channels_param else None
        return jsonify(edf_multi_epoch(job_id, start, end,
                                       app.config["UPLOAD_FOLDER"], channels))
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        logger.error(f"api_edf_epochs {job_id}: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════
# EVENT API  (v12)
# ═══════════════════════════════════════════════════════════════

@app.route("/api/edf/<job_id>/events/<int:epoch_idx>")
@login_required
@job_access_required
@csrf.exempt
def api_edf_events_epoch(job_id, epoch_idx):
    _require_job_access(job_id)
    try:
        from event_api import events_for_epoch
        evs = events_for_epoch(job_id, app.config["UPLOAD_FOLDER"], epoch_idx)
        return jsonify({"epoch": epoch_idx, "events": evs})
    except Exception as e:
        logger.error(f"api_edf_events_epoch {job_id}/{epoch_idx}: {e}")
        return jsonify({"epoch": epoch_idx, "events": [], "error": str(e)})


@app.route("/api/edf/<job_id>/events/all")
@login_required
@job_access_required
@csrf.exempt
def api_edf_events_all(job_id):
    _require_job_access(job_id)
    try:
        from event_api import EVENT_TYPES, _calc_stats, _get_tst_hours, load_events
        events = load_events(job_id, app.config["UPLOAD_FOLDER"])
        tst_h  = _get_tst_hours(job_id, app.config["UPLOAD_FOLDER"])
        stats  = _calc_stats(events, tst_h)
        return jsonify({"job_id": job_id, "events": events, "stats": stats,
                        "event_types": {t: m["label"] for t,m in EVENT_TYPES.items()}})
    except Exception as e:
        logger.error(f"api_edf_events_all {job_id}: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/edf/<job_id>/events/toggle", methods=["POST"])
@login_required
@job_access_required
@csrf.exempt
def api_edf_events_toggle(job_id):
    _require_job_access(job_id)
    if _job_busy(job_id):
        return _busy_response()
    try:
        from event_api import EVENT_TYPES as EV_TYPES
        from event_api import toggle_event_at
        payload  = request.get_json(force=True)
        ev_type  = payload.get("type", "OA")
        t_click  = float(payload.get("t_click", 0))
        duration = float(payload.get("duration", 10))
        if ev_type not in EV_TYPES:
            return jsonify({"error": f"Ongeldig type: {ev_type}"}), 400
        result = toggle_event_at(
            job_id=job_id,
            upload_folder=app.config["UPLOAD_FOLDER"],
            ev_type=ev_type,
            t_click=t_click,
            default_duration=duration,
            scorer=current_user.username)
        return jsonify(result)
    except Exception as e:
        logger.error(f"api_edf_events_toggle {job_id}: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500



@app.route("/health")
@limiter.exempt
def health():
    redis_ok = False
    try:
        redis_conn.ping()
        redis_ok = True
    except Exception:
        pass
    return jsonify({
        "status":    "ok" if redis_ok else "degraded",
        "redis":     redis_ok,
        "timestamp": datetime.utcnow().isoformat(),
        "version":   APP_VERSION,
    }), 200 if redis_ok else 503


# ═══════════════════════════════════════════════════════════════
# ERROR HANDLERS
# ═══════════════════════════════════════════════════════════════

@app.errorhandler(CSRFError)
def csrf_error(e):
    logger.warning(f"CSRF-fout: {e.description}")
    if request.is_json or request.path.startswith("/api/"):
        return jsonify({"error": "CSRF-token ongeldig of verlopen.", "code": 400}), 400
    flash(get_translation("session_expired", session.get("lang","en")), "warning")
    return redirect(url_for("index"))

@app.errorhandler(413)
def too_large(e):
    max_mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    lang = session.get("lang", "en")
    msg = get_translation("file_too_large", lang).format(max_mb=max_mb)
    if request.is_json or request.path.startswith("/api/"):
        return jsonify({"error": msg}), 413
    flash(msg, "danger")
    return redirect(url_for("upload_file"))

@app.errorhandler(403)
def forbidden(e):
    if request.is_json or request.path.startswith("/api/"):
        return jsonify({"error": str(e.description), "code": 403}), 403
    flash(str(e.description), "danger")
    return redirect(url_for("dashboard"))

@app.errorhandler(404)
def not_found(e):
    if request.is_json or request.path.startswith("/api/"):
        return jsonify({"error": str(e.description), "code": 404}), 404
    flash(str(e.description), "warning")
    return redirect(url_for("index"))

@app.errorhandler(429)
def ratelimit_exceeded(e):
    if request.is_json or request.path.startswith("/api/"):
        return jsonify({"error": "Te veel verzoeken. Wacht even.", "code": 429}), 429
    # v0.8.11 FIX: NIET redirecten — dat veroorzaakt een loop
    # (429 → redirect(index) → redirect(login) → 429 → ...)
    return render_template("generic.html",
        title="429", message=get_translation("rate_limited", session.get("lang","en")),
    ), 429

@app.errorhandler(500)
def internal_error(e):
    logger.error(f"500-fout: {e}\n{traceback.format_exc()}")
    if request.is_json or request.path.startswith("/api/"):
        return jsonify({"error": "Interne serverfout.", "code": 500}), 500
    return render_template("generic.html",
        title="500", message=get_translation("internal_error", session.get("lang","en")),
    ), 500


# ═══════════════════════════════════════════════════════════════
# DATABASE INITIALISATIE — origineel volledig bewaard
# ═══════════════════════════════════════════════════════════════

def initialize_database():
    with app.app_context():
        db.create_all()

        if db.engine.dialect.name == "sqlite":
            # ── Bestaande user-kolommen migreren ──────────────────
            cols = _sqlite_columns("user")

            for col, ctype in [
                ("password",  "VARCHAR(150)"),
                ("role",      "VARCHAR(20) DEFAULT 'user'"),
                ("site_id",   "INTEGER"),
                ("language",  "VARCHAR(5) DEFAULT 'nl'"),
                # v0.19.0: per-gebruiker voorgeselecteerd scoringsprofiel.
                # Geen DEFAULT: NULL betekent "de applicatiestandaard", en dat
                # is precies wat elke bestaande gebruiker moet houden.
                ("default_profile", "VARCHAR(64)"),
            ]:
                if cols and col not in cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(
                                f"ALTER TABLE user ADD COLUMN {col} {ctype}"))
                        logger.info("Kolom '%s' toegevoegd aan user", col)
                    except Exception as e:
                        logger.warning("Migratie '%s' mislukt: %s", col, e)

            # ── v0.23.0: site-kolom voor de studieprofiel-set ─────
            # `db.create_all()` maakt ontbrekende TABELLEN, geen ontbrekende
            # kolommen. Zonder deze stap zou productie de kolom nooit krijgen en
            # elke query erop stuklopen op een bestaande database.
            site_cols = _sqlite_columns("site")
            if site_cols and "study_profile_set" not in site_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text(
                            "ALTER TABLE site ADD COLUMN study_profile_set TEXT"))
                    logger.info("Kolom 'study_profile_set' toegevoegd aan site")
                except Exception as e:
                    logger.warning("Migratie 'study_profile_set' mislukt: %s", e)

            # Legacy wachtwoordveld kopiëren indien nodig
            cols2 = _sqlite_columns("user")
            legacy_sources = ["password_hash", "hashed_password", "password_digest"]
            src = next((c for c in legacy_sources if c in cols2), None)
            if src:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text(
                            f"UPDATE user SET password = {src} "
                            f"WHERE password IS NULL OR password = ''"))
                except Exception:
                    pass

        # ── Admin-gebruiker aanmaken / herstellen ─────────────────
        admin_plain = _cfg("ADMIN_PASSWORD", DEFAULT_ADMIN_PASSWORD)
        admin = User.query.filter_by(username="admin").first()
        # Alleen wanneer er een wachtwoord gezet moet worden, is een echt wachtwoord nodig:
        # een bestaande beheerder met een geldige hash start zonder ADMIN_PASSWORD.
        _admin_herstel_ok = True
        if not admin:
            check_admin_password(admin_plain, allow_insecure=_ALLOW_INSECURE)
        elif not admin.password or not _looks_like_werkzeug_hash(admin.password):
            # Een bestaande installatie blijft starten: de andere gebruikers mogen niet
            # buitengesloten raken omdat het beheerdersaccount stuk is. Het krijgt alleen geen
            # standaardwachtwoord meer.
            try:
                check_admin_password(admin_plain, allow_insecure=_ALLOW_INSECURE)
            except InsecureDefaults as _e:
                _admin_herstel_ok = False
                logger.error("Beheerder niet hersteld: %s", _e)
        if not admin:
            admin = User(
                username="admin",
                password=generate_password_hash(
                    admin_plain, method="pbkdf2:sha256", salt_length=16),
                role="admin",
                language="en",
            )
            db.session.add(admin)
            db.session.commit()
        else:
            changed = False
            if _admin_herstel_ok and (
                    not admin.password or not _looks_like_werkzeug_hash(admin.password)):
                admin.password = generate_password_hash(
                    admin_plain, method="pbkdf2:sha256", salt_length=16)
                changed = True
            if admin.role != "admin":
                admin.role = "admin"
                changed = True
            if changed:
                db.session.commit()

        # ── Default site aanmaken als er nog geen is ──────────────
        if not Site.query.first():
            site_cfg = {}
            try:
                cfg_path = os.path.join(os.path.dirname(__file__), "..", "config.json")
                if not os.path.exists(cfg_path):
                    cfg_path = "config.json"
                with open(cfg_path) as f:
                    site_cfg = json.load(f).get("site", {})
            except Exception:
                pass
            default_site = Site(
                name     = site_cfg.get("name",  "SleepAI"),
                address  = site_cfg.get("address",""),
                phone    = site_cfg.get("phone",  ""),
                email    = site_cfg.get("email",  ""),
                logo_path= site_cfg.get("logo_path",""),
                url      = site_cfg.get("url",    "https://sleepai.be"),
                language = "en",
            )
            db.session.add(default_site)
            db.session.commit()
            logger.info("Default site aangemaakt: %s", default_site.name)


# ═══════════════════════════════════════════════════════════════
# ENTRY POINT
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    initialize_database()
    port  = int(os.environ.get("PORT", 5000))
    debug = _cfg("DEBUG", "0") == "1"
    app.logger.info(f"YASAFlaskified v{APP_VERSION} starten op poort %d (debug=%s)", port, debug)
    app.run(host="0.0.0.0", port=port, debug=debug, use_reloader=debug)
