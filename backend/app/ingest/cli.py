"""Run the full intake (barcodes, then AI) on photos and bills from the terminal. Nothing is saved
to stock.

    python -m app.ingest.cli photo.jpg                   # barcodes + default model
    python -m app.ingest.cli back.jpg --single-item      # known barcode = no AI call
    python -m app.ingest.cli photo.jpg --model gemini-flash --json
    python -m app.ingest.cli photo.jpg --barcodes-only   # just scan and look up
    python -m app.ingest.cli --bill invoice.pdf          # read a bill (photo, screenshot or PDF)
    python -m app.ingest.cli haul.jpg --bill receipt.jpg # a trip: bill lines matched to the photo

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
from app.api.ai import split_bills
from app.barcode.decode import BarcodeImageError, decode_barcodes
from app.barcode.lookup import get_barcode_sources, lookup_barcode
from app.config import get_settings
from app.db.migrate import upgrade
from app.db.session import get_engine
from app.ingest.trip import analyze_trip
from app.inventory.units import format_money


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Recognize groceries in photos: barcodes first, then AI")
    parser.add_argument("images", nargs="*", type=Path, help="grocery photos (PDFs are read as bills)")
    parser.add_argument("--bill", action="append", type=Path, default=[],
                        help="a bill file; repeat for several photos or pages of one bill")
    parser.add_argument("--model", help="model id from models.yaml (default: the configured default)")
    parser.add_argument("--hints", help="extra information for the model")
    parser.add_argument("--single-item", action="store_true", help="photos show one product")
    parser.add_argument("--barcodes-only", action="store_true", help="only scan and look up barcodes")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = parser.parse_args(argv)

    settings = get_settings()
    settings.ensure_dirs()
    upgrade(settings.sara_db_path)
    if not args.images and not args.bill:
        parser.error("give at least one photo or --bill")
    try:
        photos = [p.read_bytes() for p in args.images]
        bills = [p.read_bytes() for p in args.bill]
    except OSError as exc:
        print(f"Can't read file: {exc}", file=sys.stderr)
        return 2
    photos, bills, notes = split_bills(photos, bills)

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
            analysis = analyze_trip(session, photos, bills, lambda: registry.provider(args.model), sources,
                                    hints=args.hints, single_item=args.single_item,
                                    image_max_side=settings.ai_image_max_side, bill_max_pages=settings.bill_max_pages)
        except ImageError as exc:
            print(f"Can't read image: {exc}", file=sys.stderr)
            return 2
        except (ProviderError, ExtractionFailedError) as exc:
            print(f"FAILED: {exc}")
            return 1

    result = analysis.result
    result.warnings[:0] = notes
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
            price = f"  {format_money(item.price)}" if item.price is not None else ""
            stock = "" if item.add_to_stock else "  (not stock)"
            bill = f"  <- bill: {item.bill_text!r} ({item.bill_match or 'bill only'})" if item.bill_text else ""
            print(f"  - {name:<35} {quantity_text(item):<22} conf {item.confidence:.2f}{price}{stock}{tag}{bill}")
            for warning in item.warnings:
                print(f"      ! {warning}")
        if result.bill:
            bill = result.bill
            print(f"bill: {bill.store_name or '?'}" + (f" ({bill.store_legal_name})" if bill.store_legal_name else "")
                  + f" | no. {bill.bill_number or '?'} | {bill.bill_date or 'no date'}"
                  + f" | {bill.images_read} image(s){', PDF text used' if bill.used_pdf_text else ''}")
            extras = [f"discount {format_money(bill.discount)}" if bill.discount else "",
                      f"tax added {format_money(bill.tax_added)}" if bill.tax_added else ""]
            extras += [f"{c.name} {format_money(c.amount)}" for c in bill.charges]
            print("      " + " | ".join(x for x in extras + [f"total {format_money(bill.total)}" if bill.total
                                                              is not None else "no total"] if x))
            if bill.check and bill.check.message:
                print(f"      ! {bill.check.message}")
            elif bill.check and bill.check.adds_up:
                print("      adds up")
        for warning in result.warnings:
            print(f"! {warning}")
    for label, call in (("photos", analysis.call), ("bill", analysis.bill_call)):
        if call:
            cost = f"${call.cost_usd:.4f}" if call.cost_usd is not None else "n/a"
            print(f"{label}: model {call.model_id} | time {call.latency_ms / 1000:.1f}s | tokens in "
                  f"{call.usage.input_tokens} out {call.usage.output_tokens} | cost {cost}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
