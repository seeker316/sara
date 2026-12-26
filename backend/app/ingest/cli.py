"""Run the full intake (barcodes, then AI) on photos from the terminal. Nothing is added to stock.

    python -m app.ingest.cli photo.jpg                   # barcodes + default model
    python -m app.ingest.cli back.jpg --single-item      # known barcode = no AI call
    python -m app.ingest.cli photo.jpg --model gemini-flash --json
    python -m app.ingest.cli photo.jpg --barcodes-only   # just scan and look up

Barcode lookups are cached in the local database (data/database/sara.db).
"""

import argparse
import sys
from pathlib import Path

from sqlmodel import Session

from app.ai.base import ProviderError
from app.ai.cli import quantity_text
from app.ai.extract import ExtractionFailedError
from app.ai.images import ImageError
from app.ai.registry import get_registry
from app.barcode.decode import BarcodeImageError, decode_barcodes
from app.barcode.lookup import get_barcode_sources, lookup_barcode
from app.config import get_settings
from app.db.migrate import upgrade
from app.db.session import get_engine
from app.ingest.pipeline import analyze_photos


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Recognize groceries in photos: barcodes first, then AI")
    parser.add_argument("images", nargs="+", type=Path)
    parser.add_argument("--model", help="model id from models.yaml (default: the configured default)")
    parser.add_argument("--hints", help="extra information for the model")
    parser.add_argument("--single-item", action="store_true", help="photos show one product")
    parser.add_argument("--barcodes-only", action="store_true", help="only scan and look up barcodes")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = parser.parse_args(argv)

    settings = get_settings()
    settings.ensure_dirs()
    upgrade(settings.sara_db_path)
    try:
        photos = [p.read_bytes() for p in args.images]
    except OSError as exc:
        print(f"Can't read image: {exc}", file=sys.stderr)
        return 2

    sources = get_barcode_sources()
    with Session(get_engine()) as session:
        if args.barcodes_only:
            for path, data in zip(args.images, photos):
                try:
                    found = decode_barcodes(data)
                except BarcodeImageError as exc:
                    print(f"{path.name}: {exc}")
                    continue
                print(f"{path.name}: {len(found)} barcode(s)")
                for hit in found:
                    info = lookup_barcode(session, hit.code, sources)
                    what = f"{info.describe()} [{info.source}]" if info.found else (info.error or "not found")
                    print(f"  {hit.code} ({hit.format}): {what}")
            return 0

        registry = get_registry()
        try:
            analysis = analyze_photos(session, photos, lambda: registry.provider(args.model), sources,
                                      hints=args.hints, single_item=args.single_item,
                                      image_max_side=settings.ai_image_max_side)
        except ImageError as exc:
            print(f"Can't read image: {exc}", file=sys.stderr)
            return 2
        except (ProviderError, ExtractionFailedError) as exc:
            print(f"FAILED: {exc}")
            return 1

    result, call = analysis.result, analysis.call
    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        for hit in result.barcodes:
            what = f"{hit.info.describe()} [{hit.info.source}]" if hit.info.found else (hit.info.error or "not found")
            print(f"barcode {hit.code} ({hit.seen_by.value}): {what}")
        print(f"{result.image_kind.value}, {len(result.items)} items" + ("" if result.ai_used else ", no AI used"))
        for item in result.items:
            name = " ".join(x for x in (item.brand, item.name) if x)
            tag = f" [{item.barcode} via {item.facts_from or item.barcode_seen_by.value}]" if item.barcode else ""
            price = f"  Rs {item.price:g}" if item.price is not None else ""
            print(f"  - {name:<35} {quantity_text(item):<22} conf {item.confidence:.2f}{price}{tag}")
            for warning in item.warnings:
                print(f"      ! {warning}")
        for warning in result.warnings:
            print(f"! {warning}")
    if call:
        cost = f"${call.cost_usd:.4f}" if call.cost_usd is not None else "n/a"
        print(f"model {call.model_id} | time {call.latency_ms / 1000:.1f}s | tokens in {call.usage.input_tokens} "
              f"out {call.usage.output_tokens} | cost {cost}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
