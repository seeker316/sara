"""The training archive (`dataset/`), kept apart from SARA's working database.

    dataset/images/<sha256>.jpg   original photos and bills (.pdf too), never resized, each stored once
    dataset/dataset.db            samples (a confirmed draft) -> photos and labels

Only items the user confirmed become labels; AI guesses never do (they stay in sara.db for
comparing models). Nothing here is deleted automatically. Export with
`python -m app.dataset.export out.jsonl`.
"""

import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

from app.db.models import utcnow

SCHEMA_VERSION = 2
SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (
    sha256 TEXT PRIMARY KEY,
    file TEXT NOT NULL,            -- relative to the dataset folder
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY,
    draft_id INTEGER NOT NULL UNIQUE,  -- the draft in sara.db it came from
    image_kind TEXT,
    source TEXT,
    confirmed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sample_photos (
    sample_id INTEGER NOT NULL REFERENCES samples(id),
    sha256 TEXT NOT NULL REFERENCES photos(sha256),
    position INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'photo',  -- photo (groceries) or bill
    PRIMARY KEY (sample_id, sha256)
);
CREATE TABLE IF NOT EXISTS labels (
    id INTEGER PRIMARY KEY,
    sample_id INTEGER NOT NULL REFERENCES samples(id),
    name TEXT NOT NULL,
    brand TEXT,
    variant TEXT,
    category TEXT,
    count REAL,
    count_kind TEXT,
    quantity REAL,                 -- total in base units (g, ml or pcs)
    base_unit TEXT,
    package_size REAL,
    package_unit TEXT,
    estimated_weight REAL,
    weight_unit TEXT,
    barcode TEXT,
    price REAL,
    product_id INTEGER,            -- product id in sara.db
    seen_in TEXT,                  -- photo, bill, both, or user (typed in)
    bill_text TEXT                 -- the bill line as printed
);
CREATE INDEX IF NOT EXISTS labels_by_sample ON labels(sample_id);
"""
UPGRADES = {  # from version n-1 to n
    2: """
ALTER TABLE sample_photos ADD COLUMN role TEXT NOT NULL DEFAULT 'photo';
ALTER TABLE labels ADD COLUMN seen_in TEXT;
ALTER TABLE labels ADD COLUMN bill_text TEXT;
""",
}


@dataclass
class Label:
    name: str
    brand: Optional[str] = None
    variant: Optional[str] = None
    category: Optional[str] = None
    count: Optional[float] = None
    count_kind: Optional[str] = None
    quantity: Optional[float] = None
    base_unit: Optional[str] = None
    package_size: Optional[float] = None
    package_unit: Optional[str] = None
    estimated_weight: Optional[float] = None
    weight_unit: Optional[str] = None
    barcode: Optional[str] = None
    price: Optional[float] = None
    product_id: Optional[int] = None
    seen_in: Optional[str] = None
    bill_text: Optional[str] = None


class Archive:
    def __init__(self, folder: Path):
        self.folder = folder
        self.images = folder / "images"
        self.db_path = folder / "dataset.db"

    def _connect(self) -> sqlite3.Connection:
        self.images.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            db.executescript(SCHEMA)
        else:
            for step in range(version + 1, SCHEMA_VERSION + 1):
                db.executescript(UPGRADES[step])
        if version < SCHEMA_VERSION:
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return db

    def add_sample(self, draft_id: int, photos: list[tuple], labels: list[Label],
                   image_kind: Optional[str] = None, source: Optional[str] = None) -> int:
        """Store a confirmed draft: files as (sha256, original file[, role]) plus its labels."""
        now = utcnow().isoformat()
        photos = [(p[0], p[1], p[2] if len(p) > 2 else "photo") for p in photos]
        with closing(self._connect()) as db, db:
            for sha, original, _ in photos:
                target = self.images / f"{sha}{original.suffix or '.jpg'}"
                if not target.exists():
                    shutil.copy2(original, target)
                db.execute("INSERT OR IGNORE INTO photos(sha256, file, added_at) VALUES (?,?,?)",
                           (sha, str(target.relative_to(self.folder)), now))
            sample_id = db.execute(
                "INSERT INTO samples(draft_id, image_kind, source, confirmed_at) VALUES (?,?,?,?)",
                (draft_id, image_kind, source, now)).lastrowid
            for position, (sha, _, role) in enumerate(photos, start=1):
                db.execute("INSERT OR IGNORE INTO sample_photos(sample_id, sha256, position, role) VALUES (?,?,?,?)",
                           (sample_id, sha, position, role))
            for label in labels:
                fields = label.__dict__
                db.execute(f"INSERT INTO labels(sample_id, {', '.join(fields)}) "
                           f"VALUES (?, {', '.join('?' for _ in fields)})", (sample_id, *fields.values()))
        return sample_id

    def stats(self) -> dict:
        with closing(self._connect()) as db:
            return {name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                    for name in ("samples", "photos", "labels")}

    def samples(self) -> Iterator[dict]:
        """Every sample with its photo files and labels, oldest first (for export)."""
        with closing(self._connect()) as db:
            for sample in db.execute("SELECT * FROM samples ORDER BY id").fetchall():
                photos = db.execute("""SELECT p.file, sp.role FROM sample_photos sp JOIN photos p ON p.sha256 = sp.sha256
                                       WHERE sp.sample_id = ? ORDER BY sp.position""", (sample["id"],)).fetchall()
                labels = db.execute("SELECT * FROM labels WHERE sample_id = ? ORDER BY id",
                                    (sample["id"],)).fetchall()
                yield {
                    "sample_id": sample["id"], "image_kind": sample["image_kind"], "source": sample["source"],
                    "confirmed_at": sample["confirmed_at"],
                    "images": [p["file"] for p in photos if p["role"] == "photo"],
                    "bills": [p["file"] for p in photos if p["role"] == "bill"],
                    "labels": [{k: row[k] for k in row.keys() if k not in ("id", "sample_id")} for row in labels],
                }
