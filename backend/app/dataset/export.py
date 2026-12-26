"""Export the training archive as JSON Lines, one confirmed photo session per line.

    python -m app.dataset.export dataset.jsonl

Image paths are relative to the dataset folder (data/dataset, or /srv/sara/dataset on the Jetson).
"""

import argparse
import json
import sys
from pathlib import Path

from app.config import get_settings
from app.dataset.archive import Archive


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export SARA's training archive as JSONL")
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    archive = Archive(get_settings().dataset_dir)
    count = 0
    with args.output.open("w") as out:
        for sample in archive.samples():
            out.write(json.dumps(sample, ensure_ascii=False) + "\n")
            count += 1
    print(f"{count} samples written to {args.output} (images under {archive.folder})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
