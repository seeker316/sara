"""Quick model test from the terminal.

    python -m app.ai.cli photo.jpg                      # default model
    python -m app.ai.cli photo.jpg --model claude-opus  # a specific model
    python -m app.ai.cli photo.jpg --all                # every model that has a key
    python -m app.ai.cli bill.jpg --hints "Blinkit order" --json
"""

import argparse
import json
import sys
from pathlib import Path

from app.ai.base import ProviderError
from app.ai.extract import ExtractionFailedError, extract_groceries
from app.ai.images import ImageError, prepare_image
from app.ai.registry import get_registry
from app.config import get_settings


def quantity_text(item) -> str:
    parts = []
    if item.count is not None:
        parts.append(f"{item.count:g} {item.count_kind.value if item.count_kind else ''}".strip())
    if item.package_size is not None:
        parts.append(f"x {item.package_size:g} {item.package_unit or ''}".strip())
    if item.estimated_weight is not None:
        parts.append(f"~{item.estimated_weight:g} {item.weight_unit or ''}".strip())
    return " ".join(parts) or "?"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Recognize groceries in photos with SARA's AI models")
    parser.add_argument("images", nargs="+", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--model", help="model id from models.yaml")
    group.add_argument("--all", action="store_true", help="run every model that has a key")
    parser.add_argument("--hints", help="extra information for the model")
    parser.add_argument("--json", action="store_true", help="print full JSON results")
    args = parser.parse_args(argv)

    settings = get_settings()
    try:
        images = [prepare_image(p.read_bytes(), max_side=settings.ai_image_max_side) for p in args.images]
    except (OSError, ImageError) as exc:
        print(f"Can't read image: {exc}", file=sys.stderr)
        return 2

    registry = get_registry()
    if args.all:
        model_ids = [s.id for s in registry.specs() if registry.key_status(s) is not False]
    else:
        model_ids = [args.model or registry.default_id]

    exit_code = 0
    for model_id in model_ids:
        print(f"\n=== {model_id} ===")
        try:
            response = extract_groceries(registry.provider(model_id), images, args.hints)
        except (ProviderError, ExtractionFailedError) as exc:
            print(f"FAILED: {exc}")
            exit_code = 1
            continue
        call, result = response.call, response.result
        if args.json:
            print(result.model_dump_json(indent=2))
        else:
            print(f"image: {result.image_kind.value}, {len(result.items)} items")
            for item in result.items:
                name = " ".join(x for x in (item.brand, item.name) if x)
                extra = f" [{item.barcode}]" if item.barcode else ""
                price = f"  Rs {item.price:g}" if item.price is not None else ""
                print(f"  - {name:<35} {quantity_text(item):<22} conf {item.confidence:.2f}{price}{extra}")
        cost = f"${call.cost_usd:.4f}" if call.cost_usd is not None else "n/a"
        print(f"time {call.latency_ms / 1000:.1f}s | tokens in {call.usage.input_tokens} out "
              f"{call.usage.output_tokens} | cost {cost} | attempts {call.attempts}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
