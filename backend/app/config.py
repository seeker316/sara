"""Runtime settings, read from environment variables prefixed with SARA_ (or a .env file)."""

import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

from dotenv import dotenv_values
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILES = (".env", "../.env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SARA_",
        env_file=ENV_FILES,
        extra="ignore",
    )

    # AI model registry. If unset: models.yaml, else models.example.yaml (here or one folder up).
    models_file: Optional[Path] = None
    # Photos are shrunk to this longest side before being sent to an AI model.
    ai_image_max_side: int = 2000
    ai_max_upload_mb: int = 20

    # Shared secret every API client must send as X-Sara-Token. Empty = no check (PC only).
    api_token: Optional[str] = None

    # The ESP32-CAM pantry camera, e.g. http://192.168.1.50. Its key goes in SARA_CAMERA_TOKEN.
    camera_url: Optional[str] = None
    camera_stream_port: int = 81

    # Online product databases asked about unknown barcodes, in order (only the number is sent).
    # Empty list = offline: only your own catalog is used. e.g. SARA_BARCODE_SOURCES='[]'
    barcode_sources: list[str] = ["openfoodfacts", "openbeautyfacts"]
    barcode_lookup_timeout: float = 8.0

    # Bills: at most this many pages of a PDF are read. Bill images go into the training archive
    # with the photos; set SARA_ARCHIVE_BILLS=false to keep them out (bills can show your name or phone).
    bill_max_pages: int = 6
    archive_bills: bool = True
    # Where-to-buy weighs recent prices more (a price this many days old counts half) and
    # ignores prices older than price_max_age_days.
    price_half_life_days: float = 60
    price_max_age_days: int = 180

    # Voice commands from the HMI: the model that turns speech into text (an id from models.yaml;
    # empty = the default model) and the longest recording accepted.
    speech_model: Optional[str] = None
    voice_max_seconds: float = 30
    # The model that turns what was said into actions (text only; empty = the default model).
    command_model: Optional[str] = None
    # Ask "Add 2 L of Milk? Say yes or no." before changing stock or the shopping list, and how
    # long such a question waits for the answer.
    voice_confirm: bool = True
    voice_confirm_seconds: float = 120

    # Run-out prediction: warn when something has this many days left (per product: lead_days).
    alert_days: int = 3

    # Speaking: the default voice (an id from the voices in models.yaml), the photo model (empty =
    # the default model), where Piper voice files are (empty = data/voices, else voices/ next to
    # models.yaml), and how much spoken audio to keep for phrases said again.
    voice: Optional[str] = None
    photo_model: Optional[str] = None
    voices_dir: Optional[Path] = None
    speech_cache_mb: int = 50
    # Start making the spoken reply as soon as the text reply is sent, so it's ready when asked.
    speak_ahead: bool = True

    # Shopping apps (shops.yaml: which apps, their fees, the planner's rules; empty = shops.yaml,
    # else shops.example.yaml, else next to models.yaml). Sign-ins are kept in shops_dir (empty =
    # data/shops), one file per app, readable by SARA only. App prices are reused this long.
    shops_file: Optional[Path] = None
    shops_dir: Optional[Path] = None
    shop_cache_minutes: float = 30

    # Public reviews: look up what people say about a product on the web, with a model that can
    # search (empty = the command model), and keep the answer this many days.
    reviews_web: bool = True
    review_model: Optional[str] = None
    review_max_age_days: int = 90

    # Preferences. What someone said counts less as it gets old (half of its weight is lost
    # after this many days, never more); what SARA learned on its own fades away fully.
    preference_half_life_days: float = 365
    learned_half_life_days: float = 120
    # Ask "How did you like it?" when the first pack of a new product is finished.
    ask_after_trying: bool = True
    # Getting to know someone: after "add Raj" (or "get to know me"), a short casual chat (what
    # they do, favourite foods, hobbies...): at most this many questions, dropped when nobody
    # answers for this long; the model (empty = the command model).
    profile_chat: bool = True
    profile_chat_max_questions: int = 8
    profile_chat_idle_seconds: float = 300
    profile_chat_model: Optional[str] = None
    # Keep each spoken answer from that chat in data/voice-samples (never sent anywhere), for
    # recognising who is speaking later; at most this many per person.
    keep_voice_samples: bool = True
    voice_samples_max: int = 20
    # Knowing who speaks from their voice (app.voiceid): the speaker model (an .onnx file; empty =
    # the first one in voiceid/ next to models.yaml, "off" = not used) and how sure is sure:
    # cosine scores against a person's voiceprints (from the voice test on 2026-12-31)
    voiceid_model: Optional[str] = None
    voiceid_sure: float = 0.50
    voiceid_maybe: float = 0.30
    voiceid_margin: float = 0.12
    # SARA's personality (app.persona): every reply said her way, with her own mood and a bond
    # with each person that grows with how they treat her. Off: plain replies. One more model
    # call per reply (empty = the command model); slower than this many seconds: the plain reply.
    personality: bool = True
    personality_model: Optional[str] = None
    personality_timeout: float = 5
    personality_history: int = 3  # earlier exchanges with the same person she sees
    personality_talk_timeout: float = 8  # chat and questions: nothing plain to say instead, so wait longer
    # Free lookups for questions (app.lookup): the weather (Open-Meteo) and facts (Wikipedia)
    lookups: bool = True
    home_place: str = "Bengaluru"  # for the weather when no place is said; PUT /home changes it
    bond_annoyance_half_life_hours: float = 6

    # Restore defaults (app.reset): clears people, tastes, stock, the list and SARA's memory of
    # people, never the collected data. Both approvers get a code by email; both are needed.
    # Set these in the Jetson's env file only (never in git): the two approvers, comma-separated,
    # and the Gmail account that sends the codes (an app password, not the account password).
    reset_emails: Optional[str] = None
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_from: Optional[str] = None  # empty: smtp_user
    reset_code_minutes: float = 10
    reset_backup_days: float = 7  # what a reset cleared is kept this long (data/database/reset-backups)
    # Checking a product for a diet rule or a quality ("vegetarian", "low sugar") when its labels
    # and name don't tell: this model (empty = the command model); answers are kept this long.
    trait_model: Optional[str] = None
    trait_max_age_days: int = 180

    # Everything SARA stores lives under this folder:
    #   database/sara.db     operational data
    #   database/context.db  compact context for prompts (built in a later step)
    #   dataset/             training archive: photos and confirmed labels
    data_dir: Path = Path("data")

    @property
    def database_dir(self) -> Path:
        return self.data_dir / "database"

    @property
    def sara_db_path(self) -> Path:
        return self.database_dir / "sara.db"

    @property
    def context_db_path(self) -> Path:
        return self.database_dir / "context.db"

    @property
    def dataset_dir(self) -> Path:
        return self.data_dir / "dataset"

    @property
    def uploads_dir(self) -> Path:
        """Original photos of drafts. Confirmed ones are also copied into the dataset."""
        return self.data_dir / "uploads"

    def ensure_dirs(self) -> None:
        for folder in (
            self.database_dir,
            self.uploads_dir,
            self.dataset_dir / "images",
            self.dataset_dir / "receipts",
        ):
            folder.mkdir(parents=True, exist_ok=True)

    @property
    def voice_samples_dir(self) -> Path:
        return self.data_dir / "voice-samples"

    @property
    def speech_cache_dir(self) -> Path:
        return self.data_dir / "speech"

    def resolve_shops_dir(self) -> Path:
        return self.shops_dir if self.shops_dir is not None else self.data_dir / "shops"

    def resolve_voices_dir(self) -> Path:
        """Piper voice files: SARA_VOICES_DIR, else data/voices, else voices/ next to models.yaml
        (on the Jetson, /config/voices: the config folder is already shared with the container)."""
        if self.voices_dir is not None:
            return self.voices_dir
        own = self.data_dir / "voices"
        if own.is_dir():
            return own
        try:
            beside = self.resolve_models_file().parent / "voices"
        except FileNotFoundError:
            return own
        return beside if beside.is_dir() else own

    def resolve_voiceid_model(self) -> Optional[Path]:
        """The speaker model file, or None when there is none (voices aren't recognised)."""
        if (self.voiceid_model or "").strip().lower() == "off":
            return None
        if self.voiceid_model:
            path = Path(self.voiceid_model)
            return path if path.is_file() else None
        try:
            folder = self.resolve_models_file().parent / "voiceid"
        except FileNotFoundError:
            return None
        found = sorted(folder.glob("*.onnx")) if folder.is_dir() else []
        return found[0] if found else None

    def resolve_models_file(self) -> Path:
        if self.models_file is not None:
            return self.models_file
        for candidate in ("models.yaml", "../models.yaml", "models.example.yaml", "../models.example.yaml"):
            path = Path(candidate)
            if path.is_file():
                return path
        raise FileNotFoundError("No models.yaml or models.example.yaml found; set SARA_MODELS_FILE")


@lru_cache
def get_settings() -> Settings:
    return Settings()


def get_secret(name: str) -> Optional[str]:
    """Read a secret (e.g. GEMINI_API_KEY) from the environment, then from .env files."""
    value = os.environ.get(name)
    if value:
        return value
    for env_file in ENV_FILES:
        if Path(env_file).is_file():
            value = dotenv_values(env_file).get(name)
            if value:
                return value
    return None
